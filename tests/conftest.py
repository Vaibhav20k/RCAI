import os

# Tests never touch the developer's real database or resume old investigations.
os.environ.setdefault("RCAI_DB_PATH", ":memory:")
os.environ.setdefault("RCAI_RESUME_ON_STARTUP", "false")
os.environ.setdefault("LOG_FORMAT", "text")
