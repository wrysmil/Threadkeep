import pytest

from threadkeep.knowledge.database import KnowledgeDatabase
from threadkeep.knowledge.repository import KnowledgeRepository


@pytest.fixture
def db(tmp_path):
    database = KnowledgeDatabase(tmp_path / "state.db")
    database.init_schema()
    return database


@pytest.fixture
def repo(db):
    return KnowledgeRepository(db)
