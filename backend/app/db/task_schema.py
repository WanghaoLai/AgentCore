"""Current ORM mappings for durable task records."""

from app.db.schema import Base
from app.db.task_schema_v1 import register_task_tables

metadata = Base.metadata
_tasks, _runs, _events, _checkpoints, _outbox, _tools = register_task_tables(metadata)


class Task(Base):
    __table__ = _tasks


class TaskRun(Base):
    __table__ = _runs


class TaskEvent(Base):
    __table__ = _events


class TaskCheckpoint(Base):
    __table__ = _checkpoints


class TaskOutbox(Base):
    __table__ = _outbox


class ToolExecution(Base):
    __table__ = _tools
