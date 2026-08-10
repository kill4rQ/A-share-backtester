"""Auditable migrations for known provider-normalization defects."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from stock_backtester.exceptions import DataValidationError

OLD_TENCENT_INTERFACE = "stock_zh_a_hist_tx_compat"
NEW_TENCENT_INTERFACE = "stock_zh_a_hist_tx_compat_v2"


@dataclass(frozen=True)
class VolumeUnitMigrationResult:
    report_path: Path
    scanned: int
    repaired: int
    skipped: int


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_csv(data: pd.DataFrame, path: Path) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    data.to_csv(temporary, index=False)
    temporary.replace(path)


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _unadjusted_needs_repair(data: pd.DataFrame) -> bool:
    volume = pd.to_numeric(data["成交量"], errors="coerce")
    amount = pd.to_numeric(data["成交额"], errors="coerce")
    close = pd.to_numeric(data["收盘"], errors="coerce")
    implied_lot_ratio = (amount / (volume * close)).replace([float("inf")], pd.NA).dropna()
    if implied_lot_ratio.empty:
        raise DataValidationError("无法用成交额、成交量和收盘价确认腾讯成交量单位")
    median = float(implied_lot_ratio.median())
    if 0.2 <= median <= 5:
        return False
    if 20 <= median <= 200:
        return True
    raise DataValidationError(f"腾讯成交量单位比值异常：median={median:.4f}")


def _qfq_needs_repair(data: pd.DataFrame, unadjusted_path: Path) -> bool:
    if not unadjusted_path.is_file():
        raise DataValidationError("缺少不复权对照，无法确认前复权文件的成交量单位")
    reference = pd.read_csv(unadjusted_path, usecols=["日期", "成交量"])
    comparison = data[["日期", "成交量"]].merge(
        reference,
        on="日期",
        suffixes=("_qfq", "_unadjusted"),
    )
    qfq = pd.to_numeric(comparison["成交量_qfq"], errors="coerce")
    unadjusted = pd.to_numeric(comparison["成交量_unadjusted"], errors="coerce")
    ratio = (unadjusted / qfq).replace([float("inf")], pd.NA).dropna()
    if ratio.empty:
        raise DataValidationError("前复权与不复权文件没有可比较的成交量")
    median = float(ratio.median())
    if 0.5 <= median <= 2:
        return False
    if 50 <= median <= 200:
        return True
    raise DataValidationError(f"前复权成交量对照比值异常：median={median:.4f}")


def repair_tencent_sz000_volume_units(
    output_dir: str | Path,
    *,
    now: datetime | None = None,
) -> VolumeUnitMigrationResult:
    """Repair the old Tencent adapter's sz000xxx lot/share normalization once."""

    root = Path(output_dir).expanduser().resolve()
    timestamp = (now or datetime.now(UTC)).astimezone(UTC)
    details: list[dict[str, object]] = []
    scanned = 0
    repaired = 0
    skipped = 0
    modes = (
        (
            "none",
            root / "raw" / "daily_unadjusted" / "provider=akshare",
        ),
        (
            "qfq",
            root / "raw" / "provider=akshare" / "adjust=qfq",
        ),
    )
    for adjust, raw_root in modes:
        coverage_root = root / "metadata" / "coverage" / f"adjust={adjust}"
        for coverage_path in sorted(coverage_root.glob("000*.json")):
            coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
            if coverage.get("provider", {}).get("interface") != OLD_TENCENT_INTERFACE:
                continue
            scanned += 1
            raw_path = raw_root / f"{coverage_path.stem}.csv"
            if not raw_path.is_file():
                raise DataValidationError(f"coverage 对应的 raw 不存在：{raw_path}")
            data = pd.read_csv(raw_path)
            required = {"日期", "成交量", "成交额", "收盘"}
            missing = sorted(required - set(data.columns))
            if missing:
                raise DataValidationError(f"{raw_path} 缺少字段：{', '.join(missing)}")
            needs_repair = (
                _unadjusted_needs_repair(data)
                if adjust == "none"
                else _qfq_needs_repair(
                    data,
                    root / "raw" / "daily_unadjusted" / "provider=akshare" / raw_path.name,
                )
            )
            before_hash = _sha256(raw_path)
            if needs_repair:
                data["成交量"] = pd.to_numeric(data["成交量"], errors="raise") * 100
                _atomic_csv(data, raw_path)
                repaired += 1
            else:
                skipped += 1
            coverage["provider"]["interface"] = NEW_TENCENT_INTERFACE
            coverage["migration"] = {
                "name": "tencent_sz000_volume_lots_to_shares",
                "applied_at": timestamp.isoformat(),
                "multiplied_by_100": needs_repair,
            }
            _atomic_json(coverage_path, coverage)
            details.append(
                {
                    "adjust": adjust,
                    "symbol": coverage_path.stem,
                    "multiplied_by_100": needs_repair,
                    "before_sha256": before_hash,
                    "after_sha256": _sha256(raw_path),
                }
            )

    report_path = (
        root
        / "metadata"
        / "validation"
        / f"tencent-volume-migration-{timestamp.strftime('%Y%m%dT%H%M%SZ')}.json"
    )
    _atomic_json(
        report_path,
        {
            "migration": "tencent_sz000_volume_lots_to_shares",
            "created_at": timestamp.isoformat(),
            "scanned": scanned,
            "repaired": repaired,
            "skipped_already_correct": skipped,
            "files": details,
            "next_step": "rebuild qfq and unadjusted annual Parquet/manifests",
        },
    )
    return VolumeUnitMigrationResult(report_path, scanned, repaired, skipped)
