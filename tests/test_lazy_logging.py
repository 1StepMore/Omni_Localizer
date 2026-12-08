"""日志模块惰性化回归锁：CLI import 不应拖进 structlog。"""
import subprocess
import sys


def test_cli_import_does_not_load_structlog():
    out = subprocess.run(
        [sys.executable, "-c",
         "import ol_cli,sys;"
         "print('structlog' in sys.modules)"],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "False", "structlog eagerly imported at CLI import"


def test_logger_still_works():
    from ol_logging import get_logger

    log = get_logger("test")
    log.info("lazy logging works")  # 不抛异常即可
