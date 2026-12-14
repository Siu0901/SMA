import asyncio
import logging
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

from sma.detect.base import OnIncident, PeriodicDetector
from sma.models import CheckResult, Incident, Kind, Source

log = logging.getLogger(__name__)

MEMINFO = Path("/proc/meminfo")
DOCKER_ROOT = Path("/var/lib/docker")
GB = 1024**3


class ResourceDetector(PeriodicDetector):
    def __init__(
        self,
        on_incident: OnIncident,
        interval_s: float,
        disk_percent: float = 90,
        memory_percent: float = 90,
    ) -> None:
        super().__init__(on_incident, interval_s)
        self._disk_percent = disk_percent
        self._memory_percent = memory_percent
        self._paths = disk_paths()
        if not MEMINFO.exists():
            log.info("%s 가 없어 메모리는 확인하지 않는다 (리눅스가 아님)", MEMINFO)


    async def scan(self) -> dict[str, Incident]:
        found: dict[str, Incident] = {}
        for path in self._paths:
            disk = await asyncio.to_thread(read_disk, path)
            if disk["percent"] >= self._disk_percent:
                found[f"disk:{path}"] = _incident(
                    Kind.DISK, {"path": path, **disk}, self._disk_percent
                )
        memory = await asyncio.to_thread(read_memory)
        if memory is not None and memory["percent"] >= self._memory_percent:
            found["memory"] = _incident(Kind.MEMORY, memory, self._memory_percent)
        return found


    async def check(self, incident: Incident) -> CheckResult:
        if incident.kind is Kind.DISK:
            disk = await asyncio.to_thread(read_disk, incident.observed["path"])
            return CheckResult(ok=disk["percent"] < self._disk_percent, observed=disk)
        memory = await asyncio.to_thread(read_memory)
        if memory is None:
            return CheckResult(ok=True, observed={})
        return CheckResult(ok=memory["percent"] < self._memory_percent, observed=memory)


def disk_paths() -> list[str]:
    """ 확인할 위치. 루트와, 도커 자료가 다른 디스크에 있으면 그곳도 본다 """
    paths = ["/"]
    try:
        if DOCKER_ROOT.exists() and os.stat(DOCKER_ROOT).st_dev != os.stat("/").st_dev:
            paths.append(str(DOCKER_ROOT))
    except OSError:
        pass  # 권한이 없으면 루트만 본다
    return paths


def read_disk(path: str) -> dict[str, float]:
    usage = shutil.disk_usage(path)
    return {
        "percent": round((usage.total - usage.free) / usage.total * 100, 1),
        "free_gb": round(usage.free / GB, 1),
        "total_gb": round(usage.total / GB, 1),
    }


def read_memory() -> dict[str, float] | None:
    """ 리눅스의 `/proc/meminfo` 를 읽는다. 없으면 None """
    if not MEMINFO.exists():
        return None
    kb: dict[str, int] = {}
    for line in MEMINFO.read_text().splitlines():
        name, _, rest = line.partition(":")
        kb[name] = int(rest.split()[0])
    total, available = kb["MemTotal"], kb["MemAvailable"]
    return {
        "percent": round((total - available) / total * 100, 1),
        "available_gb": round(available * 1024 / GB, 1),
        "total_gb": round(total * 1024 / GB, 1),
    }


def _incident(kind: Kind, observed: Mapping[str, float | str], limit: float) -> Incident:
    return Incident(
        source=Source.RESOURCE,
        kind=kind,
        container=None,
        observed={**observed, "threshold": limit},
    )