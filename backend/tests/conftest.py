import os

# 必须在导入 src.* 之前就绪：config.py 在导入时读取环境变量。
os.environ.setdefault("COMPOSE_PROJECT_NAME", "wh-test")
os.environ.setdefault("JWT_SECRET", "test-signing-secret-at-least-32-characters-long")
os.environ.setdefault("DEMO_PASSWORD", "Xuzhe-lab-2026")
os.environ.setdefault("DB_DRIVER", "postgresql+psycopg")
os.environ.setdefault("DB_USER", "scenario")
os.environ.setdefault("DB_PASSWORD", "unused")
os.environ.setdefault("DB_NAME", "scenario")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("SEED_DEMO", "false")

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://scenario@/scenario?host=/tmp/pgrun&port=17776"
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from src import database as db_module  # noqa: E402
from src.models import metadata  # noqa: E402


class FakeRedis:
    """测试环境没有 Redis，用最小内存实现代替心跳缓存。"""

    def __init__(self):
        self._store = {}

    def set(self, key, value, ex=None):
        self._store[key] = value

    def get(self, key):
        return self._store.get(key)

    def delete(self, key):
        self._store.pop(key, None)

    def ping(self):
        return True

    def ttl(self, key):
        return 10 if key in self._store else -2


# 在任何 repository/route 模块执行 “from src.database import engine” 之前替换，
# 使整个应用在测试库上运行（配置里的 host=db 在本机不可达）。
db_engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
with db_engine.connect() as conn:
    conn.execute(text("SELECT 1"))
metadata.drop_all(db_engine)
metadata.create_all(db_engine)
db_module.engine = db_engine
db_module.cache = FakeRedis()


@pytest.fixture(scope="session")
def test_engine():
    return db_engine


@pytest.fixture(scope="session")
def client():
    # 延迟导入：确保上面的 engine/cache 替换先生效。
    from src.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def isolated_database():
    # 每个用例清空全部表，保证相互独立。
    with db_engine.begin() as conn:
        for table in reversed(metadata.sorted_tables):
            conn.execute(table.delete())
    yield


@pytest.fixture
def operator():
    from src.constants import Role
    from src.models import users
    from src.security.passwords import hash_password

    email = "operator@demo.local"
    with db_engine.begin() as conn:
        conn.execute(users.insert().values(
            email=email, role=Role.OPERATOR, password_hash=hash_password("Xuzhe-lab-2026"),
        ))
    return email


@pytest.fixture
def headers(operator):
    from src.security.tokens import issue

    return {"Authorization": f"Bearer {issue(operator)}"}
