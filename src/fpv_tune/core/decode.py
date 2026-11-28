"""Decode blackbox logs (.bbl/.bfl/.csv) into a unified in-memory format.

This is the only core module that touches the filesystem. Entry points pass a
path; the analysis pipeline only sees :class:`BlackboxLog`.

Binary logs use the optional orangebox decoder. CSV files are parsed
natively - both the Blackbox Explorer
"Export as CSV" dialect and ``blackbox_decode`` output are accepted. Column
names are resolved through an alias table so 3.x logs (``rcCommands``,
``setpointRate``, ``gyroPIDderiv``) and 4.x logs (``rcCommand``, ``setpoint``,
``axisD``) both work.
"""

from __future__ import annotations

import csv
import io
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .spectrum import ensure_fs

AXES = ("roll", "pitch", "yaw")

# per-field alias tables: canonical internal name -> possible CSV columns
_AXIS_FIELDS = {
    "gyro": ["gyroADC[{i}]", "gyro[{i}]"],
    "gyro_unfilt": ["gyroUnfilt[{i}]", "gyro_scale[{i}]"],
    "setpoint": ["setpoint[{i}]", "setpointRate[{i}]"],
    "axis_p": ["axisP[{i}]", "pidSumP[{i}]"],
    "axis_i": ["axisI[{i}]", "pidSumI[{i}]"],
    "axis_d": ["axisD[{i}]", "gyroPIDderiv[{i}]", "pidSumD[{i}]"],
    "axis_f": ["axisF[{i}]", "pidSumF[{i}]"],
}
_THROTTLE_FIELDS = ["rcCommand[3]", "rcCommands[3]", "throttle"]
_TIME_UNITS = {"time (us)": 1e6, "time_us": 1e6, "time (µs)": 1e6, "time": 1e6,
               "time (ms)": 1e3, "time_ms": 1e3, "time (s)": 1, "time_s": 1}
_TIME_FIELDS = list(_TIME_UNITS)


@dataclass
class BlackboxLog:
    """Unified blackbox time-series. Arrays are per-axis dicts; deg/s units."""

    fs: float | None = None
    duration_s: float = 0.0
    time_s: np.ndarray | None = None
    gyro: dict[str, np.ndarray] = field(default_factory=dict)
    gyro_unfilt: dict[str, np.ndarray] = field(default_factory=dict)
    setpoint: dict[str, np.ndarray] = field(default_factory=dict)
    axis_p: dict[str, np.ndarray] = field(default_factory=dict)
    axis_i: dict[str, np.ndarray] = field(default_factory=dict)
    axis_d: dict[str, np.ndarray] = field(default_factory=dict)
    axis_f: dict[str, np.ndarray] = field(default_factory=dict)
    throttle: np.ndarray | None = None      # us (1000-2000) when available
    erpm: dict[str, np.ndarray] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    @property
    def has_dterm(self) -> bool:
        return bool(self.axis_d)

    @property
    def has_throttle(self) -> bool:
        return self.throttle is not None and len(self.throttle) > 0

    def summary(self) -> dict:
        return {
            "duration_s": round(self.duration_s, 1),
            "sample_rate_hz": round(self.fs, 0) if self.fs else None,
            "samples": int(len(self.time_s)) if self.time_s is not None else 0,
            "fields": {
                "gyro": bool(self.gyro),
                "setpoint": bool(self.setpoint),
                "dterm": self.has_dterm,
                "gyro_unfilt": bool(self.gyro_unfilt),
                "throttle": self.has_throttle,
                "erpm": bool(self.erpm),
            },
            "gyro_axes": list(self.gyro),
            "warnings": self.meta.get("warnings", []),
            **({"firmware": self.meta["firmware"]} if self.meta.get("firmware") else {}),
        }


# ---------------------------------------------------------------------------
# CSV decoding
# ---------------------------------------------------------------------------

def _normalise_header(name: str) -> str:
    return name.strip().lstrip("\ufeff").removeprefix("I ").strip().lower()


def decode_csv_text(text: str) -> BlackboxLog:
    """Parse CSV text (Explorer export or blackbox_decode output)."""
    # strip comment/header preamble lines ("H Field ...", "H Firmware ...")
    lines = [ln for ln in text.lstrip("\ufeff").splitlines() if ln.strip()]
    log = BlackboxLog()
    start = 0
    for i, ln in enumerate(lines):
        stripped = ln.lstrip()
        if meta := re.fullmatch(r"H[ \t]+motor_poles\s*:\s*(\d+)", stripped):
            log.meta["motor_poles"] = int(meta[1])
        if stripped.startswith(("H ", "#", '"H')) or stripped.startswith("H\t"):
            continue
        if "," in ln:
            start = i
            break
    else:
        raise ValueError("CSV 中找不到表头行（应包含 time / gyroADC 等列名）")

    reader = csv.reader(io.StringIO("\n".join(lines[start:])))
    header = [_normalise_header(h) for h in next(reader)]
    # blackbox_decode CSV prefixes data rows with the frame type letter
    rows: list[list[str]] = []
    for raw in reader:
        if not raw or all(not c.strip() for c in raw):
            continue
        frame_type = raw[0].strip()
        if frame_type in ("I", "P", "G", "S", "E"):
            if frame_type in ("I", "P"):
                rows.append(raw[1:])
        else:
            rows.append(raw)

    return _decode_rows(header, rows, log)


def _decode_rows(header, rows, log: BlackboxLog) -> BlackboxLog:
    index = {name: i for i, name in enumerate(header)}
    warnings: list[str] = []

    def col(candidates: list[str], *, required: bool = False) -> np.ndarray | None:
        for cand in candidates:
            if cand.lower() not in index:
                continue
            i = index[cand.lower()]
            try:
                values = np.array([float(row[i]) for row in rows], dtype=float)
                if len(values) and np.isfinite(values).all():
                    return values
            except (IndexError, ValueError):
                pass
            if required:
                raise ValueError(f"CSV 的 {cand} 列含缺失或非数值数据，请重新导出完整飞行段")
            warnings.append(f"已略过 {cand} 列，该列含缺失或非数值数据")
        return None

    time_field = next((name for name in _TIME_FIELDS if name in index), None)
    time_raw = col([time_field], required=True) if time_field else None
    if time_raw is None:
        raise ValueError("CSV 缺少 time 列，无法分析")
    time_s = time_raw / _TIME_UNITS[time_field]
    if np.any(np.diff(time_s) <= 0):
        raise ValueError("CSV 时间戳重复或倒退，请一次只导出一段完整飞行日志")
    log.time_s = time_s
    log.fs = ensure_fs(time_s)
    log.duration_s = float(time_s[-1] - time_s[0]) if len(time_s) > 1 else 0.0

    for i, axis in enumerate(AXES):
        for internal, aliases in _AXIS_FIELDS.items():
            arr = col([a.format(i=i) for a in aliases])
            if arr is not None:
                getattr(log, internal)[axis] = arr

    # motor eRPM columns cover motors 0-7, not just the 3 axes
    for i in range(8):
        arr = col([f"eRPM[{i}]"])
        if arr is not None:
            log.erpm[str(i)] = arr

    thr = col(_THROTTLE_FIELDS)
    if thr is not None:
        if 900 <= thr.min() <= thr.max() <= 2100:
            log.throttle = thr
        elif thr.min() >= 0 and 1 < thr.max() <= 100 and "throttle" in index:
            log.throttle = 1000 + 10 * thr
        elif thr.min() >= 0 and 0 < thr.max() <= 1:
            log.throttle = 1000 + 1000 * thr
        else:
            warnings.append("油门数据单位未识别，已略过油门分段")
    log.meta["warnings"] = warnings
    return log


# ---------------------------------------------------------------------------
# binary .bbl/.bfl decoding (optional backends)
# ---------------------------------------------------------------------------

def _decode_binary(path: str) -> BlackboxLog:
    try:
        from orangebox import Parser  # type: ignore
    except ImportError as exc:
        raise ValueError("读取二进制黑盒需要安装 fpv-tune[bbl]，也可先用 Betaflight 的黑盒查看器导出 CSV") from exc
    try:
        parser = Parser.load(path)
        if parser.reader.log_count != 1:
            raise ValueError("文件包含多个飞行段，请在黑盒查看器中选中目标段并单独导出 CSV")
        headers = parser.headers
        revision = str(headers.get("Firmware revision", ""))
        match = re.match(r"Betaflight (\d+\.\d+\.\d+)", revision, re.IGNORECASE)
        if not match:
            raise ValueError("文件头无法确认 Betaflight 固件")
        raw_scale = headers.get("gyro_scale")
        scale = struct.unpack("!f", struct.pack("!I", int(raw_scale)))[0]
        if not np.isfinite(scale) or scale <= 0:
            raise ValueError("日志中的陀螺仪比例无效")
        log = BlackboxLog(meta={"firmware": match[1], "motor_poles": headers.get("motor_poles")})
        fields = [_normalise_header(name) for name in parser.field_names]
        log = _decode_rows(fields, [frame.data for frame in parser.frames()], log)
        log.gyro = {axis: values * scale for axis, values in log.gyro.items()}
        log.gyro_unfilt = {axis: values * scale for axis, values in log.gyro_unfilt.items()}
        return log
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AssertionError, struct.error) as exc:
        raise ValueError(f"二进制日志解码失败：{exc}。也可从黑盒查看器导出该段 CSV") from exc


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------

def decode_file(path: str) -> BlackboxLog:
    """Decode any supported blackbox file. Raises ValueError with guidance."""
    suffix = Path(path).suffix.lower()
    if suffix == ".csv":
        return decode_csv_text(Path(path).read_text(encoding="utf-8-sig"))
    if suffix not in (".bbl", ".bfl", ".txt"):
        raise ValueError("日志格式不受支持，请提供 .csv、.bbl 或 .bfl 黑盒日志")
    if not Path(path).is_file():
        raise ValueError(f"找不到日志文件：{path}")

    return _decode_binary(path)
