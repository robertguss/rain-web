package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json/v2"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	laravel "go.laravel.com"
	"go.laravel.com/config"
	"go.laravel.com/crypt"
	"go.laravel.com/db"
	"go.laravel.com/db/sqlite"
	"go.laravel.com/inertia"
	"go.laravel.com/model"
	"go.laravel.com/pagination"
	"go.laravel.com/routing"
	"go.laravel.com/validation"
	"go.laravel.com/validation/rule"
	"go.laravel.com/web"
)

type User struct {
	ID        int64     `json:"id"`
	Name      string    `json:"name"`
	Email     string    `json:"email"`
	CreatedAt time.Time `json:"created_at"`
	UpdatedAt time.Time `json:"updated_at"`
}

func (User) TableName() string { return "bench_users" }

type Comment struct {
	ID        int64     `json:"id"`
	ArticleID int64     `json:"article_id"`
	UserID    int64     `json:"user_id"`
	Body      string    `json:"body"`
	Approved  bool      `json:"approved"`
	CreatedAt time.Time `json:"created_at"`
	UpdatedAt time.Time `json:"updated_at"`
}

func (Comment) TableName() string { return "bench_comments" }

type Article struct {
	ID        int64     `json:"id"`
	UserID    int64     `json:"user_id"`
	Title     string    `json:"title"`
	Slug      string    `json:"slug"`
	Body      string    `json:"body"`
	Votes     int64     `json:"votes"`
	Published bool      `json:"published"`
	CreatedAt time.Time `json:"created_at"`
	UpdatedAt time.Time `json:"updated_at"`
	User      *User     `json:"user,omitempty" model:"belongs_to,foreign_key=user_id"`
	Comments  []Comment `json:"comments,omitempty" model:"has_many,foreign_key=article_id"`
}

func (Article) TableName() string { return "bench_articles" }

type AuthorInput struct {
	Name  string `json:"name"`
	Email string `json:"email"`
}

func (a *AuthorInput) Rules() validation.Rules {
	return validation.For(a,
		rule.Field(&a.Name, rule.Required, rule.Min(2), rule.Max(100)),
		rule.Field(&a.Email, rule.Required, rule.Email, rule.Max(255)),
	)
}

type CreateArticleInput struct {
	Title     string      `json:"title"`
	Slug      string      `json:"slug"`
	Body      string      `json:"body"`
	Category  string      `json:"category"`
	Website   string      `json:"website"`
	Votes     int64       `json:"votes"`
	Published bool        `json:"published"`
	Tags      []string    `json:"tags"`
	Author    AuthorInput `json:"author"`
}

func (f *CreateArticleInput) Rules() validation.Rules {
	return validation.For(f,
		rule.Field(&f.Title, rule.Required, rule.Min(3), rule.Max(160)),
		rule.Field(&f.Slug, rule.Required, rule.AlphaDash, rule.Max(120)),
		rule.Field(&f.Body, rule.Required, rule.Min(10), rule.Max(10000)),
		rule.Field(&f.Category, rule.Required, rule.In("news", "engineering", "release", "guide")),
		rule.Field(&f.Website, rule.URL),
		rule.Field(&f.Votes, rule.Min(0), rule.Max(100000)),
		rule.Field(&f.Tags, rule.Min(1), rule.Max(5), rule.Each(rule.Required, rule.AlphaDash, rule.Max(32))),
	)
}

type PingResp struct {
	Status  string `json:"status"`
	Version string `json:"version"`
}

type OrgArticleResp struct {
	Org     string `json:"org"`
	Article int64  `json:"article"`
}

type BenchRow struct {
	Name      string `json:"name"`
	Iters     int    `json:"iters"`
	ElapsedMs int64  `json:"elapsed_ms"`
	Checksum  int64  `json:"checksum"`
}

var validCreateJSON = []byte(`{"title":"Benchmarking Rain Web Frameworks","slug":"benchmarking-rain-web-frameworks","body":"A thorough look at where time and allocations actually go across routing, database queries, models, and validation.","category":"engineering","website":"https://laravel.com","votes":42,"published":true,"tags":["rain","performance","laravel"],"author":{"name":"Taylor Otwell","email":"taylor@laravel.com"}}`)

var invalidCreateJSON = []byte(`{"title":"No","slug":"not a slug!","body":"short","category":"unknown","website":"not-a-url","votes":-5,"published":false,"tags":[],"author":{"name":"A","email":"invalid"}}`)

func appKey() string {
	raw := []byte("rain-laravel-bench-key-2026-013!")
	return "base64:" + base64.StdEncoding.EncodeToString(raw)
}

func buildApp(dbURL string, seedCount int) (*laravel.App, error) {
	cfg := config.Default()
	cfg.App.Name = "LaravelGo"
	cfg.App.Env = config.Production
	cfg.App.Debug = false
	cfg.App.URL = "http://127.0.0.1"
	cfg.App.Key = appKey()
	cfg.App.Cipher = crypt.AES256GCM
	cfg.Session.Driver = "cookie"
	cfg.Database.URL = dbURL

	app, err := laravel.New(laravel.Options{
		Config:  cfg,
		Logger:  slog.New(slog.DiscardHandler),
		Drivers: []db.Driver{sqlite.Driver},
		Middleware: func(m *laravel.Middleware, _ *config.Config) {
			m.Web.Append(inertia.Middleware{
				Version: func(*web.Request) string { return "1" },
			})
		},
		Routes: laravel.Routes{
			Health: "/up",
			API: func(route *routing.Router, _ *config.Config) {
				noop := func(*web.Request) *web.Response { return web.NoContent() }
				for i := range 50 {
					prefix := "/v1/resource" + strconv.Itoa(i)
					route.Get(prefix, noop)
					route.Post(prefix, noop)
					route.Get(prefix+"/{id}", noop).Where("id", routing.Number)
				}
				route.Get("/ping", func(*web.Request) *web.Response {
					return web.JSON(PingResp{Status: "ok", Version: laravel.Version})
				})
				route.Get("/orgs/{org}/articles/{article}", func(r *web.Request) *web.Response {
					aid, err := strconv.ParseInt(r.PathValue("article"), 10, 64)
					if err != nil {
						return web.Abort(http.StatusBadRequest)
					}
					return web.JSON(OrgArticleResp{Org: r.PathValue("org"), Article: aid})
				}).Where("article", routing.Number)
				route.Get("/articles", func(r *web.Request) *web.Response {
					articles, err := model.Query[Article]().
						Where("published", "=", true).
						With("user", "comments").
						Latest("id").
						Limit(10).
						Get(r)
					if err != nil {
						return web.Fail(err)
					}
					return web.JSON(articles)
				})
				route.Get("/articles/{article}", func(r *web.Request) *web.Response {
					article, err := model.FromRoute[Article](r, "article")
					if err != nil {
						return web.Fail(err)
					}
					return web.JSON(article)
				}).Where("article", routing.Number)
				route.Post("/articles", func(r *web.Request) *web.Response {
					input, err := r.Validate[CreateArticleInput]()
					if err != nil {
						return web.Fail(err)
					}
					article := Article{
						UserID:    1,
						Title:     input.Title,
						Slug:      input.Slug,
						Body:      input.Body,
						Votes:     input.Votes,
						Published: input.Published,
					}
					if err := model.Create(r, &article); err != nil {
						return web.Fail(err)
					}
					return web.JSON(article).WithStatus(http.StatusCreated)
				})
				route.Get("/articles-page", func(r *web.Request) *web.Response {
					pageNum := 1
					perPage := 15
					if p, err := strconv.Atoi(r.URL.Query().Get("page")); err == nil && p > 0 {
						pageNum = p
					}
					if pp, err := strconv.Atoi(r.URL.Query().Get("per_page")); err == nil && pp > 0 {
						perPage = pp
					}
					page, err := db.Table("bench_articles").
						Select("id", "user_id", "title", "slug", "body", "votes", "published", "created_at", "updated_at").
						OrderBy("id").
						Paginate[Article](r, pagination.Page{Number: pageNum, Size: perPage})
					if err != nil {
						return web.Fail(err)
					}
					return web.JSON(page)
				})
				route.Post("/validate-form", func(r *web.Request) *web.Response {
					if _, err := r.Validate[CreateArticleInput](); err != nil {
						return web.Fail(err)
					}
					return web.NoContent()
				})
			},
			Web: func(route *routing.Router, c *config.Config) {
				route.Get("/web-ping", func(*web.Request) *web.Response {
					return web.JSON(PingResp{Status: "ok", Version: laravel.Version})
				})
				route.Get("/bench-login", func(r *web.Request) *web.Response {
					r.Session().Put("user_id", "1")
					return web.Text("ok")
				})
				route.Get("/dashboard", func(r *web.Request) *web.Response {
					uid, ok := r.Session().Get("user_id").(string)
					if !ok || uid == "" {
						return web.Abort(http.StatusForbidden)
					}
					cnt, err := db.Table("bench_articles").Count(r)
					if err != nil {
						return web.Fail(err)
					}
					return inertia.Render("Dashboard", inertia.Props{
						"app_name":      c.App.Name,
						"user_id":       1,
						"article_count": cnt,
					})
				})
			},
		},
	})
	if err != nil {
		return nil, err
	}

	ctx := app.Context(context.Background())
	conn := db.From(ctx)
	for _, stmt := range []string{
		`create table if not exists bench_users (
			id integer primary key autoincrement,
			name varchar(255) not null,
			email varchar(255) not null,
			created_at datetime not null,
			updated_at datetime not null
		)`,
		`create table if not exists bench_articles (
			id integer primary key autoincrement,
			user_id bigint not null,
			title varchar(255) not null,
			slug varchar(255) not null,
			body text not null,
			votes bigint not null,
			published boolean not null,
			created_at datetime not null,
			updated_at datetime not null
		)`,
		`create table if not exists bench_comments (
			id integer primary key autoincrement,
			article_id bigint not null,
			user_id bigint not null,
			body text not null,
			approved boolean not null,
			created_at datetime not null,
			updated_at datetime not null
		)`,
		`create index if not exists bench_articles_published_idx on bench_articles (published)`,
		`create index if not exists bench_comments_article_id_idx on bench_comments (article_id)`,
	} {
		if _, err := conn.Exec(ctx, stmt); err != nil {
			_ = app.Close()
			return nil, err
		}
	}

	cnt, err := db.Table("bench_articles").Count(ctx)
	if err != nil {
		_ = app.Close()
		return nil, err
	}
	if cnt == 0 && seedCount > 0 {
		user := User{Name: "Taylor Otwell", Email: "taylor@laravel.com"}
		if err := model.Create(ctx, &user); err != nil {
			_ = app.Close()
			return nil, err
		}
		for i := range seedCount {
			article := Article{
				UserID:    user.ID,
				Title:     "Performance Engineering in Go #" + strconv.Itoa(i+1),
				Slug:      "perf-go-" + strconv.Itoa(i+1),
				Body:      "Measuring and optimizing routing, database queries, models, and validation across the request lifecycle.",
				Votes:     int64(10 + i),
				Published: true,
			}
			if err := model.Create(ctx, &article); err != nil {
				_ = app.Close()
				return nil, err
			}
			if i >= seedCount-10 {
				for j := range 3 {
					comment := Comment{
						ArticleID: article.ID,
						UserID:    user.ID,
						Body:      "Great post, comment #" + strconv.Itoa(j+1),
						Approved:  true,
					}
					if err := model.Create(ctx, &comment); err != nil {
						_ = app.Close()
						return nil, err
					}
				}
			}
		}
	}

	return app, nil
}

type discardRW struct {
	header http.Header
	status int
	bytes  int64
}

func (w *discardRW) Header() http.Header {
	if w.header == nil {
		w.header = make(http.Header, 8)
	}
	return w.header
}

func (w *discardRW) Write(p []byte) (int, error) {
	if w.status == 0 {
		w.status = http.StatusOK
	}
	w.bytes += int64(len(p))
	return len(p), nil
}

func (w *discardRW) WriteHeader(code int) {
	w.status = code
}

func (w *discardRW) reset() {
	clear(w.header)
	w.status = 0
	w.bytes = 0
}

func mintSessionCookie(app *laravel.App) (string, error) {
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "http://127.0.0.1/bench-login", nil)
	app.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		return "", fmt.Errorf("login status %d: %s", rec.Code, rec.Body.String())
	}
	for _, c := range rec.Result().Cookies() {
		if strings.Contains(c.Name, "session") {
			return c.Name + "=" + c.Value, nil
		}
	}
	return "", fmt.Errorf("no session cookie set")
}

func runBench(name string, app http.Handler, expectedStatus int, iters int, makeReq func() *http.Request) error {
	rw := &discardRW{}
	t0 := time.Now()
	var sum int64
	for range iters {
		rw.reset()
		app.ServeHTTP(rw, makeReq())
		if rw.status != expectedStatus {
			return fmt.Errorf("%s: got status %d want %d", name, rw.status, expectedStatus)
		}
		sum += rw.bytes
	}
	elapsed := time.Since(t0).Milliseconds()
	b, _ := json.Marshal(BenchRow{Name: name, Iters: iters, ElapsedMs: elapsed, Checksum: sum})
	fmt.Println(string(b))
	return nil
}

func runHotpath() error {
	app, err := buildApp("sqlite::memory:", 100)
	if err != nil {
		return err
	}
	defer func() { _ = app.Close() }()

	cookieHeader, err := mintSessionCookie(app)
	if err != nil {
		return err
	}

	vals := url.Values{
		"title":         {"Benchmarking Rain Web Frameworks"},
		"slug":          {"benchmarking-rain-web-frameworks"},
		"body":          {"A thorough look at where time and allocations actually go across routing, database queries, models, and validation."},
		"category":      {"engineering"},
		"website":       {"https://laravel.com"},
		"votes":         {"42"},
		"published":     {"true"},
		"tags[]":        {"rain", "performance", "laravel"},
		"author[name]":  {"Taylor Otwell"},
		"author[email]": {"taylor@laravel.com"},
	}
	formEncoded := vals.Encode()

	cases := []struct {
		name   string
		status int
		iters  int
		fn     func() *http.Request
	}{
		{"routing_static_json", 200, 100000, func() *http.Request {
			r := httptest.NewRequest(http.MethodGet, "http://127.0.0.1/api/ping", nil)
			r.Header.Set("Accept", "application/json")
			return r
		}},
		{"routing_param_constrained", 200, 100000, func() *http.Request {
			r := httptest.NewRequest(http.MethodGet, "http://127.0.0.1/api/orgs/laravel/articles/42", nil)
			r.Header.Set("Accept", "application/json")
			return r
		}},
		{"web_session_ping", 200, 20000, func() *http.Request {
			return httptest.NewRequest(http.MethodGet, "http://127.0.0.1/web-ping", nil)
		}},
		{"web_inertia_dashboard", 200, 15000, func() *http.Request {
			r := httptest.NewRequest(http.MethodGet, "http://127.0.0.1/dashboard", nil)
			r.Header.Set("Cookie", cookieHeader)
			r.Header.Set("X-Inertia", "true")
			r.Header.Set("X-Inertia-Version", "1")
			return r
		}},
		{"e2e_article_show", 200, 30000, func() *http.Request {
			r := httptest.NewRequest(http.MethodGet, "http://127.0.0.1/api/articles/1", nil)
			r.Header.Set("Accept", "application/json")
			return r
		}},
		{"e2e_article_list_relations", 200, 3000, func() *http.Request {
			r := httptest.NewRequest(http.MethodGet, "http://127.0.0.1/api/articles", nil)
			r.Header.Set("Accept", "application/json")
			return r
		}},
		{"e2e_article_paginate", 200, 5000, func() *http.Request {
			r := httptest.NewRequest(http.MethodGet, "http://127.0.0.1/api/articles-page?page=1&per_page=15", nil)
			r.Header.Set("Accept", "application/json")
			return r
		}},
		{"e2e_article_create_invalid", 422, 20000, func() *http.Request {
			r := httptest.NewRequest(http.MethodPost, "http://127.0.0.1/api/articles", bytes.NewReader(invalidCreateJSON))
			r.Header.Set("Content-Type", "application/json")
			r.Header.Set("Accept", "application/json")
			return r
		}},
		{"e2e_validate_form_valid", 204, 20000, func() *http.Request {
			r := httptest.NewRequest(http.MethodPost, "http://127.0.0.1/api/validate-form", strings.NewReader(formEncoded))
			r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
			r.Header.Set("Accept", "application/json")
			return r
		}},
		{"e2e_article_create_valid", 201, 5000, func() *http.Request {
			r := httptest.NewRequest(http.MethodPost, "http://127.0.0.1/api/articles", bytes.NewReader(validCreateJSON))
			r.Header.Set("Content-Type", "application/json")
			r.Header.Set("Accept", "application/json")
			return r
		}},
	}

	for _, tc := range cases {
		if err := runBench(tc.name, app, tc.status, tc.iters, tc.fn); err != nil {
			return err
		}
	}
	return nil
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: benchapp [serve <port> <db_path> | hotpath | cookie]")
		os.Exit(1)
	}
	switch os.Args[1] {
	case "hotpath":
		if err := runHotpath(); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
	case "cookie":
		app, err := buildApp("sqlite::memory:", 0)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		defer func() { _ = app.Close() }()
		ck, err := mintSessionCookie(app)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Println(ck)
	case "serve":
		port := "8081"
		dbPath := "/tmp/laravel-rain-bench/go.sqlite"
		if len(os.Args) >= 3 {
			port = os.Args[2]
		}
		if len(os.Args) >= 4 {
			dbPath = os.Args[3]
		}
		app, err := buildApp("sqlite:"+dbPath+"?_pragma=synchronous(1)", 100)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		defer func() { _ = app.Close() }()
		ln, err := net.Listen("tcp", "127.0.0.1:"+port)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Println("READY")
		_ = io.Discard
		srv := &http.Server{Handler: app}
		if err := srv.Serve(ln); err != nil && err != http.ErrServerClosed {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
	default:
		fmt.Fprintln(os.Stderr, "unknown command")
		os.Exit(1)
	}
}
