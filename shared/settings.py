from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # env_ignore_empty: an empty line in .env uses the default below.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str = "postgresql://tomato:tomato@127.0.0.1:5432/tomato"
    redis_url: str = "redis://127.0.0.1:6379/0"

    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_small_model: str = "openai/gpt-oss-20b"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    sarvam_api_key: str = ""
    sarvam_model: str = "sarvam-105b"
    gnani_api_key: str = ""
    gnani_model: str = "evon-v3.5"

    # For a stream, the first two limits apply only until its first piece.
    total_seconds: float = 40
    try_seconds: float = 15
    stream_gap_seconds: float = 15
    topic_check_seconds: float = 5
    retry_wait_seconds: float = 0.5

    redis_connect_timeout_seconds: float = 3
    redis_timeout_seconds: float = 3

    trace_list_length: int = 1000
    trace_stream: str = "traces"
    trace_stream_length: int = 5000
    # Every check costs one Redis command, day and night.
    worker_seconds: float = 15

    # Turns the cache off for all teams. Each team also has its own switch.
    cache: bool = True
    vector_model: str = "gemini-embedding-2"
    # For all cache work of one request, and for its vector alone.
    cache_seconds: float = 2
    vector_seconds: float = 1.5

    prompt_memory_seconds: float = 10
    # Needed only for changes. Without it, every change is refused.
    admin_password: str = ""

    evals_team: str = "evals"
    evals_rpm: int = 20
    evals_budget_inr: int = 10
    # For each model. Groq allows 10, and a retry or repair also needs room.
    eval_calls_a_minute: float = 8

    demo_team: str = "demo"
    demo_rpm: int = 30
    demo_budget_inr: int = 20
    # Where the refund agent finds the gateway.
    gateway_url: str = "http://127.0.0.1:8000"

    usd_to_inr: float = 94
    team_memory_seconds: float = 10
    # Opens /api/eval/team, which lets anyone create a team.
    eval_hooks: bool = False


settings = Settings()
