package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type Result struct {
	URL            string  `json:"url"`
	Method         string  `json:"method"`
	Connections    int     `json:"connections"`
	DurationMs     int64   `json:"duration_ms"`
	TotalRequests  int64   `json:"total_requests"`
	Errors         int64   `json:"errors"`
	ReqPerSec      float64 `json:"req_per_sec"`
	P50Us          int64   `json:"p50_us"`
	P95Us          int64   `json:"p95_us"`
	P99Us          int64   `json:"p99_us"`
	MaxUs          int64   `json:"max_us"`
	AvgBodyBytes   int64   `json:"avg_body_bytes"`
	ExpectedStatus int     `json:"expected_status"`
}

func buildWireRequest(method, path, host string, headers []string, body string) []byte {
	var sb strings.Builder
	sb.WriteString(method)
	sb.WriteString(" ")
	sb.WriteString(path)
	sb.WriteString(" HTTP/1.1\r\nHost: ")
	sb.WriteString(host)
	sb.WriteString("\r\nConnection: keep-alive\r\n")
	for _, h := range headers {
		if h != "" {
			sb.WriteString(h)
			sb.WriteString("\r\n")
		}
	}
	if len(body) > 0 {
		sb.WriteString(fmt.Sprintf("Content-Length: %d\r\n", len(body)))
	}
	sb.WriteString("\r\n")
	sb.WriteString(body)
	return []byte(sb.String())
}

func readHTTPResponse(br *bufio.Reader) (int, int64, error) {
	line, err := br.ReadString('\n')
	if err != nil {
		return 0, 0, err
	}
	parts := strings.SplitN(strings.TrimSpace(line), " ", 3)
	if len(parts) < 2 {
		return 0, 0, fmt.Errorf("bad status line: %q", line)
	}
	var status int
	_, err = fmt.Sscanf(parts[1], "%d", &status)
	if err != nil {
		return 0, 0, err
	}
	contentLen := int64(-1)
	chunked := false
	for {
		hl, err := br.ReadString('\n')
		if err != nil {
			return 0, 0, err
		}
		hl = strings.TrimRight(hl, "\r\n")
		if hl == "" {
			break
		}
		low := strings.ToLower(hl)
		if strings.HasPrefix(low, "content-length:") {
			val := strings.TrimSpace(hl[len("content-length:"):])
			_, _ = fmt.Sscanf(val, "%d", &contentLen)
		} else if strings.HasPrefix(low, "transfer-encoding:") && strings.Contains(low, "chunked") {
			chunked = true
		}
	}
	if status == 204 || status == 304 {
		return status, 0, nil
	}
	if chunked {
		var total int64
		for {
			szLine, err := br.ReadString('\n')
			if err != nil {
				return 0, 0, err
			}
			szLine = strings.TrimSpace(szLine)
			if semi := strings.IndexByte(szLine, ';'); semi >= 0 {
				szLine = szLine[:semi]
			}
			var sz int64
			if _, err := fmt.Sscanf(szLine, "%x", &sz); err != nil {
				return 0, 0, err
			}
			if sz == 0 {
				for {
					tl, err := br.ReadString('\n')
					if err != nil {
						return 0, 0, err
					}
					if strings.TrimRight(tl, "\r\n") == "" {
						break
					}
				}
				return status, total, nil
			}
			if _, err := io.CopyN(io.Discard, br, sz); err != nil {
				return 0, 0, err
			}
			total += sz
			if _, err := br.ReadString('\n'); err != nil {
				return 0, 0, err
			}
		}
	}
	if contentLen > 0 {
		if _, err := io.CopyN(io.Discard, br, contentLen); err != nil {
			return 0, 0, err
		}
		return status, contentLen, nil
	}
	return status, 0, nil
}

type headerList []string

func (h *headerList) String() string { return strings.Join(*h, ", ") }
func (h *headerList) Set(v string) error {
	*h = append(*h, v)
	return nil
}

func main() {
	addr := flag.String("addr", "127.0.0.1:8080", "host:port")
	method := flag.String("method", "GET", "HTTP method")
	path := flag.String("path", "/api/ping", "HTTP target path")
	body := flag.String("body", "", "request body")
	conns := flag.Int("c", 32, "concurrent keep-alive connections")
	durSec := flag.Float64("d", 3.0, "measurement duration in seconds")
	warmupMs := flag.Int("warmup-ms", 500, "warmup milliseconds")
	expectStatus := flag.Int("expect", 200, "expected HTTP status")
	var hdrs headerList
	flag.Var(&hdrs, "H", "HTTP header")
	flag.Parse()

	wire := buildWireRequest(*method, *path, *addr, hdrs, *body)
	warmupEnd := time.Now().Add(time.Duration(*warmupMs) * time.Millisecond)
	measureEnd := warmupEnd.Add(time.Duration(*durSec * float64(time.Second)))

	var totalReqs atomic.Int64
	var totalErrs atomic.Int64
	var totalBody atomic.Int64
	perWorkerLat := make([][]int64, *conns)
	var wg sync.WaitGroup

	for w := range *conns {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			lats := make([]int64, 0, 16384)
			var conn net.Conn
			var br *bufio.Reader
			defer func() {
				if conn != nil {
					_ = conn.Close()
				}
				perWorkerLat[idx] = lats
			}()
			connect := func() error {
				if conn != nil {
					_ = conn.Close()
				}
				c, err := net.DialTimeout("tcp", *addr, 5*time.Second)
				if err != nil {
					return err
				}
				if tc, ok := c.(*net.TCPConn); ok {
					_ = tc.SetNoDelay(true)
				}
				conn = c
				br = bufio.NewReaderSize(c, 32768)
				return nil
			}
			for {
				now := time.Now()
				if now.After(measureEnd) {
					break
				}
				if conn == nil {
					if err := connect(); err != nil {
						if now.After(warmupEnd) {
							totalErrs.Add(1)
						}
						time.Sleep(2 * time.Millisecond)
						continue
					}
				}
				t0 := time.Now()
				if _, err := conn.Write(wire); err != nil {
					_ = conn.Close()
					conn = nil
					if t0.After(warmupEnd) {
						totalErrs.Add(1)
					}
					continue
				}
				st, blen, err := readHTTPResponse(br)
				latUs := time.Since(t0).Microseconds()
				if err != nil {
					_ = conn.Close()
					conn = nil
					if t0.After(warmupEnd) {
						totalErrs.Add(1)
					}
					continue
				}
				if t0.After(warmupEnd) {
					if st != *expectStatus {
						totalErrs.Add(1)
					} else {
						totalReqs.Add(1)
						totalBody.Add(blen)
						if len(lats) < 200000 {
							lats = append(lats, latUs)
						}
					}
				}
			}
		}(w)
	}

	wg.Wait()

	all := make([]int64, 0, 262144)
	for _, l := range perWorkerLat {
		all = append(all, l...)
	}
	slices.Sort(all)
	pct := func(p float64) int64 {
		if len(all) == 0 {
			return 0
		}
		idx := int(float64(len(all)-1) * p)
		return all[idx]
	}
	reqs := totalReqs.Load()
	durMs := int64(*durSec * 1000.0)
	avgB := int64(0)
	if reqs > 0 {
		avgB = totalBody.Load() / reqs
	}
	res := Result{
		URL:            "http://" + *addr + *path,
		Method:         *method,
		Connections:    *conns,
		DurationMs:     durMs,
		TotalRequests:  reqs,
		Errors:         totalErrs.Load(),
		ReqPerSec:      float64(reqs) / *durSec,
		P50Us:          pct(0.50),
		P95Us:          pct(0.95),
		P99Us:          pct(0.99),
		MaxUs:          pct(1.0),
		AvgBodyBytes:   avgB,
		ExpectedStatus: *expectStatus,
	}
	out, _ := json.Marshal(res)
	fmt.Println(string(out))
}
