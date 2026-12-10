import asyncio
import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib import error, request

import numpy as np

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

try:
    from obspy import UTCDateTime
    from obspy.clients.fdsn import Client
    from obspy.core import Stream

    OBSPY_AVAILABLE = True
except ImportError:
    OBSPY_AVAILABLE = False
    print("[WARN] obspy not available")


FDSN_URLS = [
    os.getenv("FDSN_SERVER", "http://61.19.55.90:8787"),
    "http://61.19.55.90:8788",
    "http://61.19.55.90:80",
]
ACTIVE_FDSN_SERVER = None

# Wat Ratchapradit station: realtime UI http://61.19.55.90/realtime/MU/index.php?sc=TMP31
STATION = os.getenv("STATION", "TMP31")
STATION_NAME = os.getenv("STATION_NAME", "Wat Ratchapradit")
NETWORK = os.getenv("NETWORK", "MU")
CHANNELS = ["ENE", "ENN", "ENZ"]

FETCH_WINDOW = int(os.getenv("FETCH_WINDOW", "90"))
CACHE_INTERVAL = int(os.getenv("CACHE_INTERVAL", "5"))
NUM_SAMPLES = int(os.getenv("NUM_SAMPLES", "500"))
API_VALUE_DIVISOR = float(os.getenv("API_VALUE_DIVISOR", "26164"))
EXCEEDANCE_THRESHOLD = float(os.getenv("EXCEEDANCE_THRESHOLD", "0.02"))
# The data logger sometimes shifts samples between channels for a moment (a
# channel briefly reads another channel's level, ~1 g away). A sample that is
# further than this from its channel's baseline on any axis is treated as a
# glitch and ignored on all axes. Real shaking in Bangkok is far below 3 m/s^2.
MAX_VALID_ACCEL = float(os.getenv("MAX_VALID_ACCEL", "3.0"))
# Shaking oscillates through zero, so an event only ends once |x| has stayed
# at or below the threshold for this long; one earthquake gives one row.
EVENT_END_HOLD_SECONDS = float(os.getenv("EVENT_END_HOLD_SECONDS", "2.0"))

SAVE_EXCEEDANCES = os.getenv("SAVE_EXCEEDANCES", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
SUPABASE_TABLE = os.getenv("SUPABASE_TABLE", "exceedance_events")

BANGKOK_TZ = timezone(timedelta(hours=7))


app = FastAPI(
    title=f"Earthquake Data API - {STATION_NAME} ({STATION})",
    description="Real-time Earthquake Waveform API",
    version="3.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

fdsn_client = None
cached_data = None
last_fetch_time = None
is_fetching = False

# Exceedance events waiting to be written to Supabase (retried every fetch).
MAX_PENDING_EXCEEDANCES = 1000
pending_exceedances: List[Dict[str, Any]] = []
supabase_status = "not checked"
last_saved_at: Optional[str] = None
ignored_samples_last_fetch = 0


class AccelerationData(BaseModel):
    x: List[float]
    y: List[float]
    z: List[float]


class ExceedanceRange(BaseModel):
    station: str
    network: str
    threshold: float
    start_index: int
    end_index: int
    start_time: str
    end_time: str
    peak_index: int
    peak_time: str
    peak_abs_value: float
    peak_x: float
    peak_y: float
    peak_z: float
    duration_seconds: float


class EarthquakeData(BaseModel):
    timestamp: str
    server_timestamp: str
    acceleration: AccelerationData
    exceedance_threshold: float
    exceedance_ranges: List[ExceedanceRange] = Field(default_factory=list)
    cached: bool = False


def thai_now() -> datetime:
    return datetime.now(timezone.utc).astimezone(BANGKOK_TZ)


def utcdate_to_bangkok_iso(value) -> str:
    dt = value.datetime.replace(tzinfo=timezone.utc)
    return dt.astimezone(BANGKOK_TZ).isoformat()


def model_dump(model: BaseModel) -> Dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump()
    return model.dict()


def init_fdsn():
    global fdsn_client, ACTIVE_FDSN_SERVER
    if not OBSPY_AVAILABLE:
        return False

    for url in FDSN_URLS:
        try:
            temp_client = Client(url, timeout=15)
            fdsn_client = temp_client
            ACTIVE_FDSN_SERVER = url
            print(f"[INFO] Connected to: {url}")
            return True
        except Exception:
            continue

    return False


def detect_exceedance_ranges(
    acc: Dict[str, List[float]],
    sample_start_time,
    sampling_rate: float,
    threshold: float,
) -> List[ExceedanceRange]:
    if not sample_start_time or sampling_rate <= 0:
        return []

    sample_count = len(acc["x"])
    ranges: List[ExceedanceRange] = []
    active_start = None
    active_peak = None
    active_peak_value = 0.0

    def close_range(end_index: int):
        nonlocal active_start, active_peak, active_peak_value
        start_time = sample_start_time + (active_start / sampling_rate)
        end_time = sample_start_time + (end_index / sampling_rate)
        peak_time = sample_start_time + (active_peak / sampling_rate)
        ranges.append(
            ExceedanceRange(
                station=STATION,
                network=NETWORK,
                threshold=threshold,
                start_index=active_start,
                end_index=end_index,
                start_time=utcdate_to_bangkok_iso(start_time),
                end_time=utcdate_to_bangkok_iso(end_time),
                peak_index=active_peak,
                peak_time=utcdate_to_bangkok_iso(peak_time),
                peak_abs_value=active_peak_value,
                peak_x=acc["x"][active_peak],
                # Channels can return different lengths; missing samples count as 0.
                peak_y=acc["y"][active_peak] if active_peak < len(acc["y"]) else 0.0,
                peak_z=acc["z"][active_peak] if active_peak < len(acc["z"]) else 0.0,
                duration_seconds=((end_index - active_start) + 1) / sampling_rate,
            )
        )
        active_start = None
        active_peak = None
        active_peak_value = 0.0

    for index in range(sample_count):
        value = abs(acc["x"][index])
        if value > threshold:
            if active_start is None:
                active_start = index
                active_peak = index
                active_peak_value = value
            elif value > active_peak_value:
                active_peak = index
                active_peak_value = value
        elif active_start is not None:
            close_range(index - 1)

    if active_start is not None:
        close_range(sample_count - 1)

    return ranges


Series = tuple  # (start UTCDateTime, sampling rate, values)


def value_at(series: Optional[Series], t) -> float:
    if not series:
        return 0.0
    start, rate, values = series
    index = int(round((t - start) * rate))
    value = values[index] if 0 <= index < len(values) else None
    return 0.0 if value is None else value


def ignore_glitches(windows: Dict[str, Series]):
    """Mark samples that jump more than MAX_VALID_ACCEL on any axis as None.

    Returns the cleaned windows and how many sample times were ignored.
    """
    bad_times = set()
    for start, rate, values in windows.values():
        base = int(round(start.timestamp * rate))
        bad_times.update(
            base + index
            for index, value in enumerate(values)
            if value is not None and abs(value) > MAX_VALID_ACCEL
        )
    cleaned: Dict[str, Series] = {}
    for axis, (start, rate, values) in windows.items():
        base = int(round(start.timestamp * rate))
        cleaned[axis] = (
            start,
            rate,
            [None if base + index in bad_times else value for index, value in enumerate(values)],
        )
    return cleaned, len(bad_times)


class ExceedanceTracker:
    """Finds exceedance events on the x axis across successive fetches.

    Each fetch returns an overlapping window, so samples are tracked by their
    absolute time: every sample is examined once, an event still above the
    threshold at the end of a window stays open into the next fetch, and an
    event is reported once, when it ends: after |x| has stayed at or below the
    threshold for end_hold seconds, at a data gap, or at a glitch sample.
    That makes one row per real event.
    """

    MAX_GAP_SECONDS = 2.0

    def __init__(self, threshold: float, initial_samples: int, end_hold: float = 2.0):
        self.threshold = threshold
        self.initial_samples = initial_samples
        self.end_hold = end_hold
        self.last_time = None
        self.active: Optional[Dict[str, Any]] = None

    def feed(
        self,
        x: Series,
        y: Optional[Series] = None,
        z: Optional[Series] = None,
    ) -> List[ExceedanceRange]:
        start, rate, values = x
        if rate <= 0 or not values:
            return []

        if self.last_time is None:
            # After a (re)start only look at the most recent samples.
            first = max(0, len(values) - self.initial_samples)
        else:
            first = max(0, int(math.floor((self.last_time - start) * rate + 0.5)) + 1)

        completed: List[ExceedanceRange] = []
        for index in range(first, len(values)):
            t = start + index / rate
            if (
                self.active is not None
                and self.last_time is not None
                and t - self.last_time > self.MAX_GAP_SECONDS
            ):
                completed.append(self._close())

            if values[index] is None:
                # Glitch sample: ignore it, and end any event running through it.
                if self.active is not None:
                    completed.append(self._close())
                self.last_time = t
                continue

            value = abs(values[index])
            if value > self.threshold:
                if self.active is None:
                    self.active = {"start": t, "last": t, "rate": rate, "peak": -1.0}
                event = self.active
                if value > event["peak"]:
                    event.update(
                        peak=value,
                        peak_time=t,
                        peak_x=values[index],
                        peak_y=value_at(y, t),
                        peak_z=value_at(z, t),
                    )
                event["last"] = t
            elif self.active is not None and t - self.active["last"] >= self.end_hold:
                completed.append(self._close())

            self.last_time = t

        return completed

    def _close(self) -> ExceedanceRange:
        event = self.active
        self.active = None
        rate = event["rate"]
        return ExceedanceRange(
            station=STATION,
            network=NETWORK,
            threshold=self.threshold,
            # Indices are sample offsets from the start of the event.
            start_index=0,
            end_index=int(round((event["last"] - event["start"]) * rate)),
            start_time=utcdate_to_bangkok_iso(event["start"]),
            end_time=utcdate_to_bangkok_iso(event["last"]),
            peak_index=int(round((event["peak_time"] - event["start"]) * rate)),
            peak_time=utcdate_to_bangkok_iso(event["peak_time"]),
            peak_abs_value=event["peak"],
            peak_x=event["peak_x"],
            peak_y=event["peak_y"],
            peak_z=event["peak_z"],
            duration_seconds=(event["last"] - event["start"]) + 1 / rate,
        )


exceedance_tracker = ExceedanceTracker(
    EXCEEDANCE_THRESHOLD, NUM_SAMPLES, EVENT_END_HOLD_SECONDS
)


# API field name -> column name in public.exceedance_events (supabase_schema.sql).
SUPABASE_COLUMN_MAP = {
    "threshold": "threshold_mg",
    "peak_abs_value": "peak_mg",
    "peak_x": "peak_x_mg",
    "peak_y": "peak_y_mg",
    "peak_z": "peak_z_mg",
}
SUPABASE_COLUMNS = [
    SUPABASE_COLUMN_MAP.get(name, name)
    for name in (getattr(ExceedanceRange, "model_fields", None) or ExceedanceRange.__fields__)
]


def exceedance_to_supabase_row(item: ExceedanceRange) -> Dict[str, Any]:
    return {
        SUPABASE_COLUMN_MAP.get(key, key): value
        for key, value in model_dump(item).items()
    }


def supabase_configured() -> bool:
    return bool(SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)


def supabase_request(method: str, query: str, body: Optional[bytes] = None, prefer: str = ""):
    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{SUPABASE_TABLE}{query}"
    headers = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    req = request.Request(url, data=body, method=method, headers=headers)
    with request.urlopen(req, timeout=10) as response:
        return response.status


def describe_supabase_error(exc: Exception) -> str:
    if isinstance(exc, error.HTTPError):
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        return f"HTTP {exc.code} {exc.reason} {detail}".strip()
    return str(exc)


def check_supabase() -> None:
    """Check that the table exists with the expected columns (reads no rows)."""
    global supabase_status
    if not supabase_configured():
        supabase_status = "not configured"
        return
    try:
        supabase_request("GET", f"?select={','.join(SUPABASE_COLUMNS)}&limit=0")
        supabase_status = "ok"
    except Exception as exc:
        supabase_status = f"error: {describe_supabase_error(exc)}"
    print(f"[INFO] Supabase check: {supabase_status}")


def save_exceedances_to_supabase(new_ranges: List[ExceedanceRange]) -> None:
    """Queue finished events and write everything pending; retried on failure."""
    global last_saved_at, supabase_status
    if not SAVE_EXCEEDANCES:
        return

    pending_exceedances.extend(exceedance_to_supabase_row(item) for item in new_ranges)
    if len(pending_exceedances) > MAX_PENDING_EXCEEDANCES:
        dropped = len(pending_exceedances) - MAX_PENDING_EXCEEDANCES
        del pending_exceedances[:dropped]
        print(f"[WARN] Dropped {dropped} unsaved exceedance events (queue full)")
    if not pending_exceedances:
        return
    if not supabase_configured():
        print("[WARN] Supabase env vars not set; exceedance events were not saved")
        return

    batch = list(pending_exceedances)
    try:
        supabase_request(
            "POST",
            "?on_conflict=station,start_time,end_time",
            body=json.dumps(batch).encode("utf-8"),
            prefer="resolution=ignore-duplicates,return=minimal",
        )
    except Exception as exc:
        supabase_status = f"error: {describe_supabase_error(exc)}"
        print(f"[WARN] Supabase insert failed ({len(batch)} pending): {supabase_status}")
        return

    del pending_exceedances[: len(batch)]
    supabase_status = "ok"
    last_saved_at = thai_now().isoformat()
    print(f"[INFO] Saved {len(batch)} exceedance event(s) to Supabase")


def fetch_earthquake_data_sync() -> Optional[EarthquakeData]:
    global cached_data, last_fetch_time, is_fetching, fdsn_client, ignored_samples_last_fetch
    if is_fetching:
        return cached_data
    is_fetching = True

    try:
        if not OBSPY_AVAILABLE:
            return cached_data
        if fdsn_client is None:
            if not init_fdsn():
                return cached_data

        end = UTCDateTime.now()
        start = end - FETCH_WINDOW
        stream = Stream()

        for ch in CHANNELS:
            try:
                trace = fdsn_client.get_waveforms(NETWORK, STATION, "00", ch, start, end)
                stream += trace
            except Exception:
                pass

        if len(stream) == 0:
            return cached_data

        acc = {"x": [], "y": [], "z": []}
        sample_meta: Dict[str, Dict[str, Any]] = {}
        full_windows: Dict[str, Series] = {}

        for trace in stream:
            if len(trace.data) == 0:
                continue

            window_samples = trace.data.astype(float) / API_VALUE_DIVISOR
            # Median, not mean: channel-shift glitches must not move the baseline.
            baseline = float(np.median(window_samples))
            full_series: Series = (
                trace.stats.starttime,
                float(trace.stats.sampling_rate),
                (window_samples - baseline).tolist(),
            )

            ch_name = trace.stats.channel
            axis = {"ENE": "x", "ENN": "y", "ENZ": "z"}.get(ch_name)
            if axis:
                full_windows[axis] = full_series

        full_windows, ignored = ignore_glitches(full_windows)
        ignored_samples_last_fetch = ignored

        for axis, (series_start, rate, values) in full_windows.items():
            recent = values[-min(NUM_SAMPLES, len(values)) :]
            acc[axis] = [0.0 if value is None else value for value in recent]
            sample_meta[axis] = {
                "start_time": series_start + (len(values) - len(recent)) / rate,
                "sampling_rate": rate,
            }

        for axis in ["x", "y", "z"]:
            if not acc[axis]:
                acc[axis] = [0.0] * NUM_SAMPLES

        ref_meta = sample_meta.get("z") or sample_meta.get("x") or sample_meta.get("y")
        exceedance_ranges: List[ExceedanceRange] = []
        if ref_meta:
            exceedance_ranges = detect_exceedance_ranges(
                acc=acc,
                sample_start_time=ref_meta["start_time"],
                sampling_rate=ref_meta["sampling_rate"],
                threshold=EXCEEDANCE_THRESHOLD,
            )

        finished_events: List[ExceedanceRange] = []
        if "x" in full_windows:
            finished_events = exceedance_tracker.feed(
                full_windows["x"], full_windows.get("y"), full_windows.get("z")
            )
        save_exceedances_to_supabase(finished_events)

        thai_time_now = thai_now()
        data_time = thai_time_now - timedelta(seconds=5)

        data = EarthquakeData(
            timestamp=data_time.isoformat(),
            server_timestamp=thai_time_now.isoformat(),
            acceleration=AccelerationData(**acc),
            exceedance_threshold=EXCEEDANCE_THRESHOLD,
            exceedance_ranges=exceedance_ranges,
            cached=False,
        )
        cached_data = data
        last_fetch_time = thai_time_now
        return data

    except Exception as e:
        print(f"[ERROR] {e}")
        fdsn_client = None
        return cached_data
    finally:
        is_fetching = False


async def background_fetch_loop():
    while True:
        try:
            await asyncio.get_event_loop().run_in_executor(None, fetch_earthquake_data_sync)
        except Exception:
            pass
        await asyncio.sleep(CACHE_INTERVAL)


@app.on_event("startup")
async def startup():
    init_fdsn()
    asyncio.create_task(asyncio.to_thread(check_supabase))
    asyncio.create_task(background_fetch_loop())


@app.get("/data", response_model=EarthquakeData, tags=["Data"])
async def get_data():
    current_thai_time = thai_now()
    if cached_data:
        return EarthquakeData(
            timestamp=cached_data.timestamp,
            server_timestamp=current_thai_time.isoformat(),
            acceleration=cached_data.acceleration,
            exceedance_threshold=cached_data.exceedance_threshold,
            exceedance_ranges=cached_data.exceedance_ranges,
            cached=True,
        )

    empty_arr = [0.0] * NUM_SAMPLES
    return EarthquakeData(
        timestamp=(current_thai_time - timedelta(seconds=5)).isoformat(),
        server_timestamp=current_thai_time.isoformat(),
        acceleration=AccelerationData(x=empty_arr, y=empty_arr, z=empty_arr),
        exceedance_threshold=EXCEEDANCE_THRESHOLD,
        exceedance_ranges=[],
        cached=False,
    )


@app.get("/health", tags=["System"])
async def health():
    return {
        "status": "ok",
        "obspy_available": OBSPY_AVAILABLE,
        "active_fdsn_server": ACTIVE_FDSN_SERVER,
        "station": STATION,
        "station_name": STATION_NAME,
        "network": NETWORK,
        "exceedance_threshold": EXCEEDANCE_THRESHOLD,
        "supabase_configured": supabase_configured(),
        "save_exceedances": SAVE_EXCEEDANCES,
        "supabase_status": supabase_status,
        "pending_exceedances": len(pending_exceedances),
        "last_saved_at": last_saved_at,
        "open_exceedance": exceedance_tracker.active is not None,
        "max_valid_accel": MAX_VALID_ACCEL,
        "event_end_hold_seconds": EVENT_END_HOLD_SECONDS,
        "ignored_samples_last_fetch": ignored_samples_last_fetch,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", 7860)))
