"""Inspect one synthetic batch with the existing validator and restricted reader."""

import os
import re
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy.exc import SQLAlchemyError

from backend.data_quality import finding, summarize
from backend.data_quality_tools import _engine
from scripts.generate_orders import DATA
from scripts.validate_batch import (BatchValidationError, batch_fingerprint, check_orders,
                                    extract_batch_files, read_verified_batch, reference_data)

INCOMING = DATA / "incoming"
FILES = ("manifest.json", "raw_orders.csv", "raw_items.csv")
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 5 * 1024 * 1024


def _snapshot(batch_id, target):
    """Copy bounded regular files through no-follow directory descriptors."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(INCOMING, flags)
    try:
        batch_fd = os.open(batch_id, flags, dir_fd=root_fd)
        try:
            if set(os.listdir(batch_fd)) != set(FILES):
                raise FileNotFoundError("Required batch files unavailable")
            total = 0
            for name in FILES:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=batch_fd)
                with os.fdopen(fd, "rb") as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                        raise ValueError("Unsafe or oversized file")
                    data = source.read(MAX_FILE_BYTES + 1)
                    total += len(data)
                    if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                        raise ValueError("Batch exceeds size limits")
                    (target / name).write_bytes(data)
        finally:
            os.close(batch_fd)
    finally:
        os.close(root_fd)


def _safe_error(error):
    """Extract only known structural locations and fixed reason categories."""
    message = str(error)
    match = re.search(r"\b(raw_orders\.csv|raw_items\.csv|manifest\.json)(?: row (\d+))?(?: (id|customer|ordered_at|store_id|subtotal|tax_paid|order_total|order_id|sku))?", message)
    example = {"observed": "validation failure", "expected": "valid synthetic batch"}
    if match:
        example["file"] = match.group(1)
        if match.group(2):
            example["row"] = int(match.group(2))
        if match.group(3):
            example["field"] = match.group(3)
    reasons = (("missing column sku", "missing required sku column"),
               ("expected nonnegative integer cents", "expected nonnegative integer cents"),
               ("duplicate order ID", "duplicate order ID"), ("duplicate item ID", "duplicate item ID"),
               ("unknown customer ID", "unknown customer ID"), ("unknown store ID", "unknown store ID"),
               ("unknown product SKU", "unknown product SKU"), ("order absent from this batch", "order absent from batch"),
               ("differs from subtotal plus tax", "total differs from subtotal plus tax"),
               ("differs from store tax rounded half up", "tax differs from expected amount"),
               ("invalid JSON", "invalid manifest JSON"), ("SHA-256 differs from manifest", "checksum mismatch"))
    example["reason"] = next((safe for needle, safe in reasons if needle in message), "synthetic validation failed")
    if example["reason"] == "missing required sku column":
        example["field"] = "sku"
    return example


def inspect_quality_batch(batch_id):
    """Inspect a batch without loading it or exposing raw input values."""
    if not isinstance(batch_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", batch_id):
        raise ValueError("Invalid batch ID")
    source = {"kind": "incoming_synthetic_batch", "identity": batch_id}
    engine = None
    try:
        with TemporaryDirectory(prefix="quality-batch-") as temporary:
            root = Path(temporary)
            directory = root / batch_id
            directory.mkdir()
            _snapshot(batch_id, directory)
            manifest, _ = extract_batch_files(batch_id, root)
            source["fingerprint"] = batch_fingerprint(manifest)
            manifest, business_date, orders, items = read_verified_batch(batch_id, root)
            engine = _engine()
            with engine.connect() as conn, conn.begin():
                conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                conn.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
                check_orders(orders, items, business_date, reference_data(conn))
        item = finding("synthetic.validator", source, "pass", 0)
    except BatchValidationError as error:
        item = finding("synthetic.validator", source, "fail", None, [_safe_error(error)], complete=False,
                       limitations=["Validation stopped at the first error; remaining checks were not assessed."])
    except FileNotFoundError:
        item = finding("synthetic.validator", source, "error", None, complete=False, limitations=["Batch directory or required files unavailable."])
    except (SQLAlchemyError, OSError) as error:
        reason = "Database unavailable." if isinstance(error, SQLAlchemyError) else "Batch files unavailable or unsafe."
        item = finding("synthetic.validator", source, "error", None, complete=False, limitations=[reason])
    except ValueError:
        item = finding("synthetic.validator", source, "error", None, complete=False, limitations=["Batch files exceed limits or are unsafe."])
    except Exception:
        item = finding("synthetic.validator", source, "error", None, complete=False, limitations=["Batch inspection failed internally."])
    finally:
        if engine is not None:
            engine.dispose()
    return summarize(source, [item], ["synthetic.validator"])
