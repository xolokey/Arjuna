"""Live weather feed from Open-Meteo (free, no API key).

Polls current conditions for every city in the network and emits a WEATHER
FeedEvent when conditions cross operational thresholds. Duplicate alerts for
the same city/phenomenon are suppressed for an hour.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from ..domain import FeedEvent, FeedKind
from ..store import OpsStore

log = logging.getLogger("weather")
URL = "https://api.open-meteo.com/v1/forecast"


def classify(current: dict) -> Optional[tuple[str, float]]:
    """Map Open-Meteo current conditions to (phenomenon, intensity 0..1) or None."""
    code = int(current.get("weather_code") or 0)
    gust = float(current.get("wind_gusts_10m") or 0)       # km/h
    vis = current.get("visibility")                          # metres
    snow = float(current.get("snowfall") or 0)               # cm/h
    if code in (95, 96, 99):
        return "thunderstorm", 0.9 if code == 99 else 0.75
    if code in (71, 73, 75, 77, 85, 86) or snow > 0.5:
        return "snow", min(1.0, 0.5 + snow / 4 + (0.3 if code in (75, 86) else 0))
    if code in (56, 57, 66, 67):
        return "ice", 0.8
    if gust >= 60:
        return "wind", min(1.0, gust / 100)
    if code in (45, 48) or (vis is not None and float(vis) < 400):
        return "fog", 0.8 if (vis is not None and float(vis) < 200) else 0.6
    return None


class WeatherPoller:
    def __init__(self, store: OpsStore, submit, interval_s: int) -> None:
        self.store, self.submit, self.interval = store, submit, interval_s
        self._last: dict[tuple[str, str], datetime] = {}
        self.last_poll: Optional[datetime] = None
        self.last_error: Optional[str] = None

    async def poll_once(self, client: httpx.AsyncClient) -> int:
        cities = list(self.store.cities.values())
        params = {
            "latitude": ",".join(str(c.lat) for c in cities),
            "longitude": ",".join(str(c.lon) for c in cities),
            "current": "weather_code,wind_gusts_10m,visibility,snowfall",
            "timezone": "UTC",
        }
        r = await client.get(URL, params=params)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else [data]
        now = datetime.now(timezone.utc)
        emitted = 0
        for city, row in zip(cities, rows):
            hit = classify(row.get("current", {}))
            if not hit:
                continue
            phen, intensity = hit
            key = (city.code, phen)
            if key in self._last and now - self._last[key] < timedelta(hours=1):
                continue
            self._last[key] = now
            await self.submit(FeedEvent(kind=FeedKind.WEATHER, source="open-meteo", location=city.code,
                                        phenomenon=phen, intensity=round(intensity, 2), window_start=now,
                                        window_end=now + timedelta(hours=2), received_at=now,
                                        note=f"Open-Meteo current: {row.get('current')}"))
            emitted += 1
        self.last_poll = now
        return emitted

    async def run(self) -> None:
        async with httpx.AsyncClient(timeout=15) as client:
            while True:
                try:
                    n = await self.poll_once(client)
                    self.last_error = None
                    log.info("weather poll ok, %d alert(s)", n)
                except Exception as e:  # network errors must not stop the poller
                    self.last_error = f"{type(e).__name__}: {e}"
                    log.warning("weather poll failed: %s", self.last_error)
                await asyncio.sleep(self.interval)
