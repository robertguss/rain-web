use std::env;
use std::time::Instant;

use axum::body::Body;
use base64::Engine;
use http::Request as HttpRequest;
use http_body_util::BodyExt;
use laravel::Application;
use laravel::config::Env;
use laravel::config::app::Environment;
use laravel::config::database::ConnectionConfig;
use laravel::config::session::Driver;
use laravel::crypt::Cipher;
use laravel::db;
use laravel::http::{Json, StatusCode};
use laravel::inertia::{self, Page, props};
use laravel::model::{BelongsTo, HasMany, create, model};
use laravel::pagination::Paginator;
use laravel::prelude::*;
use laravel::time::Timestamp;
use laravel::validation::{Valid, Validate};
use serde::{Deserialize, Serialize};
use tower::ServiceExt;

#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;

#[model(table = "bench_users")]
pub struct User {
    pub id: i64,
    pub name: String,
    pub email: String,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

#[model(table = "bench_comments")]
pub struct Comment {
    pub id: i64,
    pub article_id: i64,
    pub user_id: i64,
    pub body: String,
    pub approved: bool,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
}

#[model(table = "bench_articles")]
pub struct Article {
    pub id: i64,
    pub user_id: i64,
    pub title: String,
    pub slug: String,
    pub body: String,
    pub votes: i64,
    pub published: bool,
    pub created_at: Timestamp,
    pub updated_at: Timestamp,
    #[belongs_to(foreign_key = "user_id")]
    pub user: BelongsTo<User>,
    #[has_many(foreign_key = "article_id")]
    pub comments: HasMany<Comment>,
}

#[derive(Deserialize, Validate)]
pub struct AuthorInput {
    #[validate(required, min_length(2), max_length(100))]
    pub name: String,
    #[validate(required, email, max_length(255))]
    pub email: String,
}

#[derive(Deserialize, Validate)]
#[validate(anyone)]
pub struct CreateArticleInput {
    #[validate(required, min_length(3), max_length(160))]
    pub title: String,
    #[validate(required, alpha_dash, max_length(120))]
    pub slug: String,
    #[validate(required, min_length(10), max_length(10000))]
    pub body: String,
    #[validate(required, one_of(["news", "engineering", "release", "guide"]))]
    pub category: String,
    #[validate(url)]
    pub website: String,
    #[validate(min_value(0), max_value(100000))]
    pub votes: i64,
    #[serde(default)]
    pub published: bool,
    #[validate(min_items(1), max_items(5), each(required, alpha_dash, max_length(32)))]
    pub tags: Vec<String>,
    pub author: AuthorInput,
}

#[derive(Serialize)]
struct PingResp {
    status: &'static str,
    version: &'static str,
}

#[derive(Serialize)]
struct OrgArticleResp {
    org: String,
    article: i64,
}

#[derive(Serialize)]
struct BenchRow {
    name: &'static str,
    iters: usize,
    elapsed_ms: u128,
    checksum: usize,
}

#[laravel::query]
struct PageQuery {
    per_page: Option<u64>,
}

struct HandleInertia;

impl inertia::Middleware for HandleInertia {
    fn version(&self) -> Option<String> {
        Some("1".to_owned())
    }

    fn root_view(&self, page: &inertia::RootPage<'_>) -> laravel::Result<laravel::view::Html> {
        Ok(page.body())
    }
}

const VALID_CREATE_JSON: &str = r#"{"title":"Benchmarking Rain Web Frameworks","slug":"benchmarking-rain-web-frameworks","body":"A thorough look at where time and allocations actually go across routing, database queries, models, and validation.","category":"engineering","website":"https://laravel.com","votes":42,"published":true,"tags":["rain","performance","laravel"],"author":{"name":"Taylor Otwell","email":"taylor@laravel.com"}}"#;

const INVALID_CREATE_JSON: &str = r#"{"title":"No","slug":"not a slug!","body":"short","category":"unknown","website":"not-a-url","votes":-5,"published":false,"tags":[],"author":{"name":"A","email":"invalid"}}"#;

const VALID_FORM_BODY: &str = "title=Benchmarking+Rain+Web+Frameworks&slug=benchmarking-rain-web-frameworks&body=A+thorough+look+at+where+time+and+allocations+actually+go+across+routing%2C+database+queries%2C+models%2C+and+validation.&category=engineering&website=https%3A%2F%2Flaravel.com&votes=42&published=true&tags%5B%5D=rain&tags%5B%5D=performance&tags%5B%5D=laravel&author%5Bname%5D=Taylor+Otwell&author%5Bemail%5D=taylor%40laravel.com";

fn app_key() -> String {
    let raw = b"rain-laravel-bench-key-2026-013!";
    format!("base64:{}", base64::engine::general_purpose::STANDARD.encode(raw))
}

async fn noop() -> StatusCode {
    StatusCode::NO_CONTENT
}

async fn ping() -> Json<PingResp> {
    Json(PingResp {
        status: "ok",
        version: env!("CARGO_PKG_VERSION"),
    })
}

async fn org_article(Params((org, article)): Params<(String, i64)>) -> Json<OrgArticleResp> {
    Json(OrgArticleResp { org, article })
}

async fn article_show(article: Article) -> Json<Article> {
    Json(article)
}

async fn article_list() -> laravel::Result<Json<Vec<Article>>> {
    let articles = Article::query()
        .filter(Article::published.eq(true))
        .with((Article::user, Article::comments))
        .order_by(Article::id.desc())
        .limit(10)
        .get()
        .await?;
    Ok(Json(articles))
}

async fn article_paginate(Query(q): Query<PageQuery>) -> laravel::Result<Json<Paginator<Article>>> {
    let per_page = q.per_page.unwrap_or(15);
    let page = Article::query()
        .order_by(Article::id.asc())
        .paginate(per_page)
        .await?;
    Ok(Json(page))
}

async fn article_store(Valid(input): Valid<CreateArticleInput>) -> laravel::Result<(StatusCode, Json<Article>)> {
    let article = create!(Article {
        user_id: 1,
        title: input.title,
        slug: input.slug,
        body: input.body,
        votes: input.votes,
        published: input.published,
    })
    .await?;
    Ok((StatusCode::CREATED, Json(article)))
}

async fn validate_form(Valid(_input): Valid<CreateArticleInput>) -> StatusCode {
    StatusCode::NO_CONTENT
}

async fn bench_login(session: Session) -> &'static str {
    session.put("user_id", "1");
    "ok"
}

async fn dashboard(session: Session) -> laravel::Result<Page> {
    let uid: Option<String> = session.get("user_id");
    if uid.is_none() {
        return Err(laravel::abort(StatusCode::FORBIDDEN));
    }
    let count = db::table("bench_articles").count().await?;
    Ok(inertia::render(
        "Dashboard",
        props! {
            "app_name" => "LaravelRust",
            "user_id" => 1_i64,
            "article_count" => count,
        },
    ))
}

fn build_app(db_url: String) -> Application {
    let is_mem = db_url == "sqlite::memory:";
    Application::configure()
        .replace_env(Env::default())
        .with_config(move |config, _| {
            config.app.name = "LaravelRust".into();
            config.app.env = Environment::Production;
            config.app.debug = false;
            config.app.url = "http://127.0.0.1".into();
            config.app.key = Some(app_key());
            config.app.cipher = Cipher::Aes256Gcm;
            config.session.driver = Driver::Cookie;
            let mut conn = ConnectionConfig::new(db_url.clone());
            if is_mem {
                conn.max_connections = 1;
            }
            config.database.default = "app".into();
            config.database.add_connection("app", conn);
        })
        .with_middleware(|middleware, _| {
            middleware.web(|web| {
                web.append(inertia::middleware(HandleInertia));
            });
        })
        .with_routing(|routing, _| {
            routing
                .health("/up")
                .api(|route| {
                    for i in 0..50 {
                        let base = format!("/v1/resource{i}");
                        route.get(&base, noop);
                        route.post(&base, noop);
                        route.get(&format!("{base}/{{id}}"), noop);
                    }
                    route.get("/ping", ping);
                    route.get("/orgs/{org}/articles/{article}", org_article);
                    route.get("/articles", article_list);
                    route.get("/articles/{article}", article_show);
                    route.post("/articles", article_store);
                    route.get("/articles-page", article_paginate);
                    route.post("/validate-form", validate_form);
                })
                .web(|route| {
                    route.get("/web-ping", ping);
                    route.get("/bench-login", bench_login);
                    route.get("/dashboard", dashboard);
                });
        })
        .create()
}

async fn init_and_seed(app: &Application, seed_count: usize) -> laravel::Result<()> {
    app.scope(async || {
        let conn = db::default_connection()?;
        for stmt in [
            "create table if not exists bench_users (id integer primary key autoincrement, name varchar(255) not null, email varchar(255) not null, created_at datetime not null, updated_at datetime not null)",
            "create table if not exists bench_articles (id integer primary key autoincrement, user_id bigint not null, title varchar(255) not null, slug varchar(255) not null, body text not null, votes bigint not null, published boolean not null, created_at datetime not null, updated_at datetime not null)",
            "create table if not exists bench_comments (id integer primary key autoincrement, article_id bigint not null, user_id bigint not null, body text not null, approved boolean not null, created_at datetime not null, updated_at datetime not null)",
            "create index if not exists bench_articles_published_idx on bench_articles (published)",
            "create index if not exists bench_comments_article_id_idx on bench_comments (article_id)",
        ] {
            conn.query(stmt).statement().await?;
        }
        let existing = db::table("bench_articles").count().await?;
        if existing == 0 && seed_count > 0 {
            let user = create!(User {
                name: "Taylor Otwell".to_owned(),
                email: "taylor@laravel.com".to_owned(),
            })
            .await?;
            for i in 0..seed_count {
                let article = create!(Article {
                    user_id: user.id,
                    title: format!("Performance Engineering in Rust #{}", i + 1),
                    slug: format!("perf-rust-{}", i + 1),
                    body: "Measuring and optimizing routing, database queries, models, and validation across the request lifecycle.".to_owned(),
                    votes: 10 + (i as i64),
                    published: true,
                })
                .await?;
                if i + 10 >= seed_count {
                    for j in 0..3 {
                        let _ = create!(Comment {
                            article_id: article.id,
                            user_id: user.id,
                            body: format!("Great post, comment #{}", j + 1),
                            approved: true,
                        })
                        .await?;
                    }
                }
            }
        }
        Ok(())
    })
    .await
}

async fn mint_cookie(router: &axum::Router) -> String {
    let req = HttpRequest::builder()
        .method("GET")
        .uri("http://127.0.0.1/bench-login")
        .header("host", "127.0.0.1")
        .body(Body::empty())
        .unwrap();
    let resp = router.clone().oneshot(req).await.unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    for val in resp.headers().get_all(http::header::SET_COOKIE) {
        if let Ok(s) = val.to_str() {
            if let Some(pair) = s.split(';').next() {
                if pair.contains("session") {
                    return pair.to_owned();
                }
            }
        }
    }
    panic!("no session cookie minted");
}

async fn bench_case<F>(
    name: &'static str,
    router: &axum::Router,
    expected_status: u16,
    iters: usize,
    mut make_req: F,
) where
    F: FnMut() -> HttpRequest<Body>,
{
    let t0 = Instant::now();
    let mut sum: usize = 0;
    for _ in 0..iters {
        let resp = router.clone().oneshot(make_req()).await.unwrap();
        let st = resp.status().as_u16();
        assert_eq!(st, expected_status, "{name}: status {st} != {expected_status}");
        let bytes = resp.into_body().collect().await.unwrap().to_bytes();
        sum = sum.wrapping_add(bytes.len());
    }
    let elapsed_ms = t0.elapsed().as_millis();
    let row = BenchRow {
        name,
        iters,
        elapsed_ms,
        checksum: sum,
    };
    println!("{}", serde_json::to_string(&row).unwrap());
}

async fn run_hotpath() {
    let app = build_app("sqlite::memory:".to_owned());
    app.boot().await.unwrap();
    init_and_seed(&app, 100).await.unwrap();
    let router = app.into_router();
    let cookie = mint_cookie(&router).await;

    bench_case("routing_static_json", &router, 200, 100000, || {
        HttpRequest::builder()
            .method("GET")
            .uri("http://127.0.0.1/api/ping")
            .header("host", "127.0.0.1")
            .header("accept", "application/json")
            .body(Body::empty())
            .unwrap()
    })
    .await;

    bench_case("routing_param_constrained", &router, 200, 100000, || {
        HttpRequest::builder()
            .method("GET")
            .uri("http://127.0.0.1/api/orgs/laravel/articles/42")
            .header("host", "127.0.0.1")
            .header("accept", "application/json")
            .body(Body::empty())
            .unwrap()
    })
    .await;

    bench_case("web_session_ping", &router, 200, 20000, || {
        HttpRequest::builder()
            .method("GET")
            .uri("http://127.0.0.1/web-ping")
            .header("host", "127.0.0.1")
            .body(Body::empty())
            .unwrap()
    })
    .await;

    bench_case("web_inertia_dashboard", &router, 200, 15000, || {
        HttpRequest::builder()
            .method("GET")
            .uri("http://127.0.0.1/dashboard")
            .header("host", "127.0.0.1")
            .header("cookie", cookie.as_str())
            .header("x-inertia", "true")
            .header("x-inertia-version", "1")
            .body(Body::empty())
            .unwrap()
    })
    .await;

    bench_case("e2e_article_show", &router, 200, 30000, || {
        HttpRequest::builder()
            .method("GET")
            .uri("http://127.0.0.1/api/articles/1")
            .header("host", "127.0.0.1")
            .header("accept", "application/json")
            .body(Body::empty())
            .unwrap()
    })
    .await;

    bench_case("e2e_article_list_relations", &router, 200, 3000, || {
        HttpRequest::builder()
            .method("GET")
            .uri("http://127.0.0.1/api/articles")
            .header("host", "127.0.0.1")
            .header("accept", "application/json")
            .body(Body::empty())
            .unwrap()
    })
    .await;

    bench_case("e2e_article_paginate", &router, 200, 5000, || {
        HttpRequest::builder()
            .method("GET")
            .uri("http://127.0.0.1/api/articles-page?page=1&per_page=15")
            .header("host", "127.0.0.1")
            .header("accept", "application/json")
            .body(Body::empty())
            .unwrap()
    })
    .await;

    bench_case("e2e_article_create_invalid", &router, 422, 20000, || {
        HttpRequest::builder()
            .method("POST")
            .uri("http://127.0.0.1/api/articles")
            .header("host", "127.0.0.1")
            .header("content-type", "application/json")
            .header("accept", "application/json")
            .body(Body::from(INVALID_CREATE_JSON))
            .unwrap()
    })
    .await;

    bench_case("e2e_validate_form_valid", &router, 204, 20000, || {
        HttpRequest::builder()
            .method("POST")
            .uri("http://127.0.0.1/api/validate-form")
            .header("host", "127.0.0.1")
            .header("content-type", "application/x-www-form-urlencoded")
            .header("accept", "application/json")
            .body(Body::from(VALID_FORM_BODY))
            .unwrap()
    })
    .await;

    bench_case("e2e_article_create_valid", &router, 201, 5000, || {
        HttpRequest::builder()
            .method("POST")
            .uri("http://127.0.0.1/api/articles")
            .header("host", "127.0.0.1")
            .header("content-type", "application/json")
            .header("accept", "application/json")
            .body(Body::from(VALID_CREATE_JSON))
            .unwrap()
    })
    .await;
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!("usage: laravel-rust-bench [serve <port> <db_path> | hotpath | cookie]");
        std::process::exit(1);
    }
    match args[1].as_str() {
        "hotpath" => run_hotpath().await,
        "cookie" => {
            let app = build_app("sqlite::memory:".to_owned());
            app.boot().await.unwrap();
            let router = app.into_router();
            println!("{}", mint_cookie(&router).await);
        }
        "serve" => {
            let port = args.get(2).map(String::as_str).unwrap_or("8082");
            let db_path = args.get(3).map(String::as_str).unwrap_or("/tmp/laravel-rain-bench/rust.sqlite");
            let db_url = format!("sqlite://{db_path}?mode=rwc&journal_mode=wal&synchronous=normal&busy_timeout=5000");
            let app = build_app(db_url);
            app.boot().await.unwrap();
            init_and_seed(&app, 100).await.unwrap();
            let router = app.into_router();
            let listener = tokio::net::TcpListener::bind(format!("127.0.0.1:{port}")).await.unwrap();
            println!("READY");
            axum::serve(listener, router).await.unwrap();
        }
        _ => {
            eprintln!("unknown command");
            std::process::exit(1);
        }
    }
}
