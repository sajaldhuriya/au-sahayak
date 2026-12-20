"""Bootstrap V3 with fresh local-only secrets. Never copy provider configuration."""
from pathlib import Path
import secrets
import json

root = Path(__file__).resolve().parents[1]
def secret():
    return secrets.token_hex(32)

def write(path, values):
    with path.open("x", encoding="utf8") as out:
        for key, value in values.items():
            out.write(f"{key}={value}\n")

if __name__=="__main__":
    env=root/".env"
    infra=root/".env.observability"
    if env.exists() or infra.exists():
        raise SystemExit("V3 already configured. Refusing to rotate installed keys.")
    idx=root/"data/indexes/v2_cpu"
    for name in ("evaluation","sqlite","staging"):
        (root/"data"/name).mkdir(parents=True,exist_ok=True)
    (root/"run-logs").mkdir(exist_ok=True)
    pg, s3, bridge = secret(),secret(),secret()
    public, private = "pk-lf-"+secret(), "sk-lf-"+secret()
    write(infra, dict(POSTGRES_PASSWORD=pg, DATABASE_URL=f"postgresql://postgres:{pg}@postgres:5432/postgres",
        REDIS_AUTH=secret(),CLICKHOUSE_PASSWORD=secret(),SALT=secret(),ENCRYPTION_KEY=secret(),
        NEXTAUTH_SECRET=secret(),MINIO_ROOT_USER="auadmin",MINIO_ROOT_PASSWORD=s3,
        LANGFUSE_INIT_ORG_ID="au-local",LANGFUSE_INIT_ORG_NAME="AU Lab",
        LANGFUSE_INIT_PROJECT_ID="au-v3",LANGFUSE_INIT_PROJECT_NAME="AU Sahayak V3",
        LANGFUSE_INIT_PROJECT_SECRET_KEY=private,LANGFUSE_INIT_PROJECT_PUBLIC_KEY=public,
        LANGFUSE_INIT_USER_EMAIL="developer@au.localhost.test",LANGFUSE_INIT_USER_NAME="AU Developer",
        LANGFUSE_INIT_USER_PASSWORD="Au3!"+secret(),LANGFLOW_SUPERUSER="auadmin",
        LANGFLOW_SUPERUSER_PASSWORD="Au3!"+secret(),LANGFLOW_SECRET_KEY=secrets.token_urlsafe(32)+"=",AU_FLOW_TOKEN=bridge))
    write(env,dict(AU_ENV="local",INDEX_VERSION="v3",QDRANT_URL="http://127.0.0.1:6339",
        QDRANT_COLLECTION="au_bank_rag_v3",ADMIN_SECRET_KEY=secret(),
        RAW_JSON_PATH=idx/"raw/au_bank_rag_clean.json", FALLBACK_JSON_PATH=idx/"raw/au_bank_rag_clean.json",
        STATE_DB_PATH=idx/"ingestion_state.db",PARENT_DB_PATH=idx/"parent_chunks.db",CACHE_DB_PATH=idx/"semantic_cache.db",
        AU_SCRAPER_PYTHON=root/"admin_scraper/.venv/Scripts/python.exe",AU_WEB_INTERACTIVE="false",WEB_FALLBACK_ENABLED="false",
        DEEPSEEK_API_KEY="",GROQ_API_KEY="",LIVE_CHAT_PROVIDER="deepseek",GROQ_FAILOVER_ENABLED="true",
        ANSWER_CACHE_ENABLED="true",AU_TRACE_MODE="development",AU_TRACE_EXPORT="langfuse",
        LANGFUSE_PUBLIC_KEY=public,LANGFUSE_SECRET_KEY=private,LANGFUSE_BASE_URL="http://127.0.0.1:3000",
        AU_FLOW_TOKEN=bridge,AU_LOCAL_EXCERPTS="false",AU_TRACE_EXCERPTS="true",
        CHAT_ALLOWED_ORIGINS=json.dumps([f"http://{host}:{port}" for host in ("127.0.0.1","localhost") for port in (5175,8003)])))
    print("Local settings created. Login details are in .env.observability only.")
