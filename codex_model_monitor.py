#!/usr/bin/env python3
"""Artificial Analysis model monitor for Windows.

This is a small, dependency-light desktop overlay.  It polls the public
Artificial Analysis public model pages without mixing Radar snapshots,
renders selected model configurations, and tracks the
visibility/minimized state of the Codex desktop application.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wintypes
import json
import math
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import tkinter as tk
from tkinter import messagebox


# Optional Windows UI Automation support.  Codex is an Electron application,
# but it exposes its model picker through the standard UIA tree.  We prefer
# that tree over screen coordinates so DPI scaling, windowed mode, and the
# overlay position cannot redirect a click to another row.
try:
    import comtypes
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as _UIA
except Exception:  # pragma: no cover - depends on the Windows runtime
    comtypes = None
    _UIA = None


# ---------------------------------------------------------------------------
# Configuration

DEFAULT_API_URL = "https://codexradar.com/api/intelligence-efficiency-metrics"
AA_COST_PAGES = {
    ("gpt-6-astra", "xhigh"): ("gpt-6-astra-xhigh", "GPT-6 Astra (xhigh)"),
    ("gpt-6-astra", "max"): ("gpt-6-astra", "GPT-6 Astra (max)"),
    ("gpt-6-astra", "low"): ("gpt-6-astra-low", "GPT-6 Astra (low)"),
    ("gpt-6-astra", "medium"): ("gpt-6-astra-medium", "GPT-6 Astra (medium)"),
    ("gpt-6-astra", "high"): ("gpt-6-astra-high", "GPT-6 Astra (high)"),
    ("gpt-6.1-sol", "low"): ("gpt-6-1-sol-low", "GPT-6.1 Sol (low)"),
    ("gpt-6.1-sol", "medium"): ("gpt-6-1-sol-medium", "GPT-6.1 Sol (medium)"),
    ("gpt-6.1-sol", "high"): ("gpt-6-1-sol-high", "GPT-6.1 Sol (high)"),
    ("gpt-6.1-sol", "max"): ("gpt-6-1-sol", "GPT-6.1 Sol (max)"),
    ("gpt-6.1-sol", "xhigh"): ("gpt-6-1-sol-xhigh", "GPT-6.1 Sol (xhigh)"),
    ("gpt-6-luna", "max"): ("gpt-6-luna", "GPT-6 Luna (max)"),
    ("gpt-5.6-luna", "max"): ("gpt-5-6-luna", "GPT-5.6 Luna (max)"),
    ("gpt-6-sol", "none"): ("gpt-6-sol-non-reasoning", "GPT-6 Sol (Non-reasoning)"),
    ("gpt-6-sol", "low"): ("gpt-6-sol-low", "GPT-6 Sol (low)"),
    ("gpt-6-sol", "medium"): ("gpt-6-sol-medium", "GPT-6 Sol (medium)"),
    ("gpt-6-sol", "high"): ("gpt-6-sol-high", "GPT-6 Sol (high)"),
    ("gpt-6-sol", "xhigh"): ("gpt-6-sol-xhigh", "GPT-6 Sol (xhigh)"),
    ("gpt-6-sol", "max"): ("gpt-6-sol", "GPT-6 Sol (max)"),
}


def parse_aa_cost(page: str, slug: str, label: str) -> float:
    """Read only the public structured Cost per Task dataset, exact tier."""
    flight_cost_pattern = re.compile(
        r'"intelligenceIndexCostPerTask"\s*:\s*\{\s*"cost"\s*:\s*'
        r'\{\s*"total"\s*:\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)'
    )
    decoder = json.JSONDecoder()
    for attributes, body in re.findall(r"<script([^>]*)>(.*?)</script>", page, re.S):
        if "application/ld+json" in attributes:
            try:
                dataset = json.loads(body)
            except ValueError:
                dataset = None
            if isinstance(dataset, dict) and dataset.get("@type") == "Dataset" and dataset.get("name") == "Cost per Task":
                for row in dataset.get("data", []):
                    if row.get("label") != label or row.get("detailsUrl") != "/models/" + slug:
                        continue
                    value = row.get("costPerIntelligenceIndexTask")
                    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                        return float(value)

        # Artificial Analysis now embeds its exact tier cost in public
        # Next.js Flight data; the adjacent JSON-LD Dataset is metadata-only.
        if label not in page or slug not in page:
            continue
        cursor = 0
        marker = "self.__next_f.push("
        while True:
            push_at = body.find(marker, cursor)
            if push_at < 0:
                break
            start = push_at + len(marker)
            try:
                payload, end = decoder.raw_decode(body, start)
            except ValueError:
                cursor = start + 1
                continue
            cursor = end
            if not isinstance(payload, list):
                continue
            for fragment in payload:
                if not isinstance(fragment, str):
                    continue
                match = flight_cost_pattern.search(fragment)
                if match:
                    value = float(match.group(1))
                    if math.isfinite(value) and value >= 0:
                        return value
    raise ValueError("AA 未提供该档位的任务成本")


def parse_aa_metrics(page: str, slug: str, label: str, model: str, effort: str) -> Metric:
    """Read AA's page-selected model, never a neighbouring comparison model.

    AA publishes the weighted decode duration in seconds in its Flight model
    object; its public minutes chart divides this value by 60.  This excludes
    time to first token and overhead and is not Codex task wall-clock time.
    """
    decoder = json.JSONDecoder()
    fragments: list[str] = []
    marker = "self.__next_f.push("
    for _attributes, body in re.findall(r"<script([^>]*)>(.*?)</script>", page, re.S):
        cursor = 0
        while True:
            push_at = body.find(marker, cursor)
            if push_at < 0:
                break
            start = push_at + len(marker)
            try:
                payload, cursor = decoder.raw_decode(body, start)
            except ValueError:
                cursor = start + 1
                continue
            if isinstance(payload, list) and len(payload) >= 2 and payload[0] == 1:
                fragments.extend(part for part in payload[1:] if isinstance(part, str))

    def number(value: Any) -> float | None:
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            return float(value)
        return None

    # Restrict the search to the actual selected model prop.  Model dropdowns
    # contain other exact slugs, so matching a slug anywhere in the page is unsafe.
    flight_text = "".join(fragments)
    for match in re.finditer(r'"currentModel"\s*:\s*', flight_text):
        try:
            row, _end = decoder.raw_decode(flight_text, match.end())
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("slug") != slug:
            continue
        # AA display labels may change capitalization without changing the
        # actual model. Only this presentation field is case-insensitive;
        # slug, release identity, and reasoning tier remain exact below.
        name = row.get("name")
        if not isinstance(name, str) or name.strip().casefold() != label.strip().casefold():
            continue
        release = row.get("release")
        tier = row.get("effort")
        aa_release = {"gpt-5.6-luna": "gpt-5-6-luna", "gpt-6.1-sol": "gpt-6-1-sol"}.get(model, model)
        if not isinstance(release, dict) or release.get("slug") != aa_release:
            continue
        non_reasoning = (model == "gpt-6-sol" and effort == "none"
                         and slug == "gpt-6-sol-non-reasoning" and tier is None)
        if not non_reasoning and (not isinstance(tier, dict) or tier.get("slug") != effort):
            continue
        cost_data = row.get("intelligenceIndexCostPerTask")
        cost_parts = cost_data.get("cost") if isinstance(cost_data, dict) else None
        cost = number(cost_parts.get("total")) if isinstance(cost_parts, dict) else None
        seconds = number(row.get("intelligenceIndexTimePerTask"))
        iq = number(row.get("intelligenceIndex"))
        tone = next((spec[3] for spec in MODEL_SPECS if spec[:2] == (model, effort)), "neutral")
        return Metric(model=model, effort=effort, label=label, tone=tone,
                      iq=iq, cost=cost, minutes=seconds / 60 if seconds is not None else None,
                      source="aa", estimated=row.get("intelligenceIndexIsEstimated") is True)
    raise ValueError("AA 页面未提供身份及推理档位完全匹配的模型数据")


def fetch_aa_metrics() -> FetchResult:
    """Fetch public AA model pages only, preserving partial availability."""
    def fetch(item):
        key, (slug, label) = item
        for attempt in range(2):
            try:
                request = urllib.request.Request("https://artificialanalysis.ai/models/" + slug,
                                                 headers={"User-Agent": "CodexModelMonitor/1.0",
                                                          "Cache-Control": "no-cache", "Pragma": "no-cache"})
                with urllib.request.urlopen(request, timeout=15) as response:
                    final_url = response.geturl().split("?", 1)[0].rstrip("/")
                    if final_url != "https://artificialanalysis.ai/models/" + slug:
                        raise ValueError("AA 模型页面重定向不匹配")
                    page = response.read().decode("utf-8")
                metric = parse_aa_metrics(page, slug, label, *key)
                return key, replace(metric, fetched_at=datetime.now(timezone.utc).isoformat()), None
            except urllib.error.HTTPError as exc:
                # Missing tiers and explicit HTTP errors are not network EOFs.
                return key, None, f"{key[0]} {key[1]}: {exc}"
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt == 0:
                    continue
                return key, None, f"{key[0]} {key[1]}: {exc}"
            except Exception as exc:
                return key, None, f"{key[0]} {key[1]}: {exc}"
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(fetch, AA_COST_PAGES.items()))
    metrics = {key: metric for key, metric, _error in results if metric is not None}
    errors = [error for _key, _metric, error in results if error]
    return FetchResult(metrics=metrics, observed_at=None, fetched_at=datetime.now(timezone.utc),
                       error="; ".join(errors) if not metrics else None,
                       metric_errors={key: error for key, _metric, error in results if error})


def fetch_aa_costs() -> dict[tuple[str, str], float]:
    # Public page-embedded JSON, not an undocumented/private billing API.
    def fetch(item):
        key, (slug, label) = item
        try:
            request = urllib.request.Request("https://artificialanalysis.ai/models/" + slug,
                                             headers={"User-Agent": "CodexModelMonitor/1.0"})
            with urllib.request.urlopen(request, timeout=15) as response:
                page = response.read().decode("utf-8")
            return key, parse_aa_cost(page, slug, label)
        except Exception:
            return key, None
    with ThreadPoolExecutor(max_workers=3) as pool:
        return {key: cost for key, cost in pool.map(fetch, AA_COST_PAGES.items()) if cost is not None}
DEFAULT_FALLBACK_URL = "https://codexradar.com/data/intelligence-efficiency.json?v=20260804-activity24h"
FAST_RADAR_URL = "https://codexradar.com/data/fast-radar-history.json"
# Codex Reset Observatory's public, read-only forecast feed.  This is a
# third-party heuristic and is displayed separately from the model metrics.
RESET_OBSERVATORY_URL = "https://codexreset.org/"
# Hermes' standalone sender reuses the Feishu credentials already configured
# in Hermes (~/.hermes/.env + config.yaml).  No Feishu token is copied into
# this monitor.  ``feishu`` means Hermes' configured home channel; users can
# override it with ``feishu:<chat_id>`` when a different chat is desired.
HERMES_EXECUTABLE_ENV = "HERMES_EXECUTABLE"
HERMES_FEISHU_TARGET_ENV = "HERMES_FEISHU_TARGET"
DEFAULT_HERMES_FEISHU_TARGET = "feishu"
HERMES_SEND_TIMEOUT_SECONDS = 25
RESET_ALERT_THRESHOLD = 0.90
RESET_ALERT_COOLDOWN_SECONDS = 24 * 60 * 60
# The public Codex Radar page documents Fast as approximately 2.5x the
# Standard cost.  It does not publish a per-model Fast price feed, so the
# overlay marks this part as an estimate rather than presenting it as a bill.
FAST_COST_MULTIPLIER = 2.5
SOL61_MODEL = "gpt-6.1-sol"
SOL61_EFFORTS = ("low", "medium", "high", "xhigh", "max")
SOL61_INFO = (
    "GPT-6.1 Sol\n"
    "推理档位：low / medium（默认）/ high / xhigh / max\n"
    "上下文：1,050,000 tokens；最大输出：128,000 tokens\n"
    "知识截止：2026-04-30\n\n"
    "官方 API 标准价格（美元 / 每百万 tokens）：\n"
    "输入 $2；缓存输入 $0.10；缓存写入 $2.50；输出 $10\n"
    "输入超过 272K：输入 $4；缓存输入 $0.20；缓存写入 $5；输出 $15\n"
    "Fast 为标准价格的 2 倍；Batch/Flex 为标准价格的一半。\n\n"
    "任务均价、智力和耗时等待对应 GPT-6.1 Sol 的公开评测，\n"
    "不会使用 GPT-6 Sol 的旧结果。每 10 分钟检查新数据。\n\n"
    "来源：https://developers.openai.com/api/docs/models/gpt-6.1-sol"
)


def fast_cost_multiplier(model: str) -> float:
    return 2.0 if model == SOL61_MODEL else FAST_COST_MULTIPLIER

# Require a modest sample count before presenting third-party IQ as a score.
# Duration averages remain visible at lower counts, with the sample count shown
# so users can judge how tentative those measurements are.
MIN_METRIC_SAMPLE_COUNT = 10
# Codex Radar IQ is a third-party aggregate, not an OpenAI score. Display it
# after the sample threshold and keep the count visible for context.
HIDE_THIRD_PARTY_IQ_MODELS = frozenset()
DEFAULT_REFRESH_MS = 10 * 60 * 1000
WINDOW_POLL_MS = 160
HOTKEY_POLL_MS = 180

SIZE_PRESETS = {
    # Several compact choices are available; there is intentionally no large
    # preset because the overlay already has generous standard dimensions.
    "tiny": (168, 104, "特小"),
    "small": (196, 108, "小"),
    "standard": (232, 112, "标准"),
}

SETTINGS_SCHEMA = "codex-model-monitor"
SETTINGS_VERSION = 1
SETTINGS_DIR_NAME = "CodexModelMonitor"
SETTINGS_FILE_NAME = "settings.json"
MAX_MANUAL_OFFSET = 100_000
LEGACY_MODEL_ID_MIGRATIONS = {
    "gpt-5.6-sol": "gpt-6.1-sol",
}


def _settings_file_path() -> str:
    """Return the per-user settings path without placing state in the repo."""
    # LOCALAPPDATA is the stable Windows location for application-local
    # settings.  The home-directory fallback keeps the monitor usable in
    # stripped-down/test environments where the variable is unavailable.
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, SETTINGS_DIR_NAME, SETTINGS_FILE_NAME)

MODEL_SPECS = (
    ("gpt-6.1-sol", "low", "GPT-6.1 Sol low", "gold"),
    ("gpt-6.1-sol", "medium", "GPT-6.1 Sol medium", "gold"),
    ("gpt-6.1-sol", "high", "GPT-6.1 Sol high", "gold"),
    ("gpt-6.1-sol", "max", "GPT-6.1 Sol max", "gold"),
    ("gpt-6.1-sol", "xhigh", "GPT-6.1 Sol xhigh", "gold"),
    ("gpt-6-luna", "max", "GPT-6 Luna max", "neutral"),
    ("gpt-6-astra", "low", "Astra low", "purple"),
    ("gpt-6-astra", "medium", "Astra medium", "purple"),
    ("gpt-6-astra", "high", "Astra high", "purple"),
    ("gpt-6-astra", "xhigh", "Astra xhigh", "purple"),
    ("gpt-6-astra", "max", "Astra max", "purple"),
    ("gpt-6-astra", "ultra", "Astra ultra", "purple"),
    ("gpt-5.6-luna", "max", "GPT-5.6 Luna max", "neutral"),
    ("gpt-6-sol", "none", "GPT-6 Sol none", "gold"),
    ("gpt-6-sol", "low", "GPT-6 Sol low", "gold"),
    ("gpt-6-sol", "medium", "GPT-6 Sol medium", "gold"),
    ("gpt-6-sol", "high", "GPT-6 Sol high", "gold"),
    ("gpt-6-sol", "xhigh", "GPT-6 Sol xhigh", "gold"),
    ("gpt-6-sol", "max", "GPT-6 Sol max", "gold"),
)

COLORS = {
    "window": "#0a1020",
    "panel": "#101a2c",
    "panel_alt": "#0d1626",
    "border": "#253450",
    "text": "#e7edf8",
    "muted": "#8492aa",
    "dim": "#5f6d84",
    "gold": "#f2c117",
    "gold_bg": "#1b1b20",
    "gold_border": "#6f5b16",
    "neutral": "#d8dfef",
    "neutral_bg": "#20283a",
    "neutral_border": "#6c7890",
    "purple": "#a36bff",
    "purple_bg": "#1f173b",
    "purple_border": "#6040a3",
    "good": "#60d394",
    "warn": "#f4bd57",
    "error": "#ff7787",
}


@dataclass(frozen=True)
class Metric:
    model: str
    effort: str
    label: str
    tone: str
    iq: float | None = None
    cost: float | None = None
    minutes: float | None = None
    samples: int | None = None
    observed_at: str | None = None
    stale: bool = False
    estimated: bool = False
    source: str = "radar"
    fetched_at: str | None = None


@dataclass(frozen=True)
class FastRadarMetric:
    """Published Standard/Fast timing comparison for one model family."""

    family: str
    acceleration: float | None = None
    observed_at: str | None = None


@dataclass(frozen=True)
class ResetForecast:
    """Public Reset Observatory forecast, normalized to 0..1 probabilities."""

    probability24h: float | None = None
    probability48h: float | None = None
    expectation: str | None = None
    updated_at: str | None = None
    stale: bool = False


@dataclass(frozen=True)
class FetchResult:
    metrics: dict[tuple[str, str], Metric]
    observed_at: str | None
    fetched_at: datetime
    error: str | None = None
    fallback: bool = False
    fast_metrics: dict[str, FastRadarMetric] | None = None
    reset_forecast: ResetForecast | None = None
    reset_error: str | None = None
    aa_costs: dict[tuple[str, str], float] | None = None
    metric_errors: dict[tuple[str, str], str] | None = None


def metric_has_sufficient_samples(metric: Metric | None) -> bool:
    """Whether the Radar aggregate has enough tasks to show a third-party IQ score."""
    return metric is not None and (metric.source == "aa" or (metric.samples is not None and metric.samples >= MIN_METRIC_SAMPLE_COUNT))


def is_iq_score_displayable(metric: Metric | None) -> bool:
    """Whether a third-party IQ aggregate is allowed on a model card."""
    return (
        metric is not None
        and metric.model not in HIDE_THIRD_PARTY_IQ_MODELS
        and metric.iq is not None
        and metric_has_sufficient_samples(metric)
    )


def order_cards_by_visible_iq(
    cards: list[Any],
    iq_by_card: dict[Any, float | None],
    original_order: dict[tuple[str, str], int],
) -> list[Any]:
    """Rank visible scores while keeping score-hidden models in fixed slots."""
    pinned: dict[int, Any] = {}
    rankable: list[Any] = []
    source_order = sorted(
        cards,
        key=lambda card: original_order[(card.model, card.effort)],
    )
    for slot, card in enumerate(source_order):
        if card.model in HIDE_THIRD_PARTY_IQ_MODELS:
            pinned[slot] = card
        else:
            rankable.append(card)

    rankable.sort(
        key=lambda card: (
            iq_by_card[card] is None,
            -(iq_by_card[card] or 0.0),
            original_order[(card.model, card.effort)],
        )
    )
    ranked_iter = iter(rankable)
    ordered: list[Any] = []
    for slot in range(len(cards)):
        ordered.append(pinned[slot] if slot in pinned else next(ranked_iter))
    return ordered


def radar_sample_count(item: dict[str, Any]) -> int | None:
    """Read the aggregate's total count, never its rolling 24-hour run count."""
    for key in ("total", "sample_count", "runs_total"):
        value = _int(item.get(key))
        if value is not None and value >= 0:
            return value
    return None


def parse_radar_metrics(points: list[Any], observed_at: str | None = None) -> dict[tuple[str, str], Metric]:
    """Normalize Codex Radar rows without treating recent activity as sample size."""
    metrics: dict[tuple[str, str], Metric] = {}
    for item in points:
        if not isinstance(item, dict):
            continue
        model = str(item.get("model") or item.get("model_id") or "").strip().lower()
        effort = str(item.get("effort") or item.get("reasoning_effort") or "").strip().lower()
        if not model or not effort:
            continue
        iq_value = item.get("iq") if item.get("iq") is not None else item.get("score")
        price_value = item.get("average_price_usd") if item.get("average_price_usd") is not None else item.get("cost_usd")
        minutes_value = item.get("average_minutes") if item.get("average_minutes") is not None else item.get("minutes")
        metrics[(model, effort)] = Metric(
            model=model,
            effort=effort,
            label="",
            tone="neutral",
            iq=_num(iq_value),
            cost=_num(price_value),
            minutes=_num(minutes_value),
            samples=radar_sample_count(item),
            observed_at=str(item.get("source_updated_at") or observed_at or "") or None,
        )
    return metrics


class Win32:
    """Small subset of user32/kernel32 used by the overlay."""

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @classmethod
    def enable_dpi_awareness(cls) -> None:
        """Make Tk and Win32 coordinates use the same physical-pixel space."""
        try:
            # PER_MONITOR_AWARE_V2.  This must run before Tk creates a window.
            setter = cls.user32.SetProcessDpiAwarenessContext
            setter.argtypes = [ctypes.c_void_p]
            setter.restype = wintypes.BOOL
            if setter(ctypes.c_void_p(-4)):
                return
        except (AttributeError, OSError, TypeError, ValueError):
            pass
        try:
            shcore = ctypes.windll.shcore
            shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        except (AttributeError, OSError, TypeError):
            pass

    @classmethod
    def enum_windows(cls) -> Iterable[int]:
        handles: list[int] = []

        @cls.EnumWindowsProc
        def callback(hwnd: int, _lparam: int) -> bool:
            handles.append(int(hwnd))
            return True

        cls.user32.EnumWindows(callback, 0)
        return handles

    @classmethod
    def window_text(cls, hwnd: int) -> str:
        length = cls.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        cls.user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value

    @classmethod
    def class_name(cls, hwnd: int) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        cls.user32.GetClassNameW(hwnd, buffer, 256)
        return buffer.value

    @classmethod
    def pid_for_window(cls, hwnd: int) -> int:
        pid = wintypes.DWORD()
        cls.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    @classmethod
    def process_path(cls, pid: int) -> str:
        # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
        handle = cls.kernel32.OpenProcess(0x1000 | 0x0010, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if cls.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return ""
        finally:
            cls.kernel32.CloseHandle(handle)

    @classmethod
    def visible(cls, hwnd: int) -> bool:
        return bool(cls.user32.IsWindowVisible(hwnd))

    @classmethod
    def minimized(cls, hwnd: int) -> bool:
        return bool(cls.user32.IsIconic(hwnd))

    @classmethod
    def rect(cls, hwnd: int) -> tuple[int, int, int, int] | None:
        rect = wintypes.RECT()
        if not cls.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)

    @classmethod
    def foreground(cls) -> int:
        return int(cls.user32.GetForegroundWindow())

    @classmethod
    def root_owner(cls, hwnd: int) -> int:
        """Return the root owner for a foreground popup/menu window."""
        GA_ROOTOWNER = 3
        return int(cls.user32.GetAncestor(hwnd, GA_ROOTOWNER)) if hwnd else 0

    @classmethod
    def topmost(cls, hwnd: int, value: bool) -> None:
        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        set_window_pos = cls.user32.SetWindowPos
        set_window_pos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        set_window_pos.restype = wintypes.BOOL
        set_window_pos(
            wintypes.HWND(hwnd),
            wintypes.HWND(HWND_TOPMOST if value else HWND_NOTOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )

    @classmethod
    def raise_normal(cls, hwnd: int) -> None:
        """Raise a normal window within the current non-topmost z-order group."""
        HWND_TOP = 0
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        set_window_pos = cls.user32.SetWindowPos
        set_window_pos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        set_window_pos.restype = wintypes.BOOL
        set_window_pos(
            wintypes.HWND(hwnd),
            wintypes.HWND(HWND_TOP),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )

    @classmethod
    def register_hotkey(cls, hwnd: int, hotkey_id: int) -> bool:
        # Ctrl+Alt+M.  Register against the current thread's message queue,
        # not the Tk window: the overlay can be withdrawn and Codex may own
        # the foreground window while the global hotkey still must arrive.
        # MOD_NOREPEAT keeps a held key from toggling repeatedly.
        del hwnd
        return bool(cls.user32.RegisterHotKey(None, hotkey_id, 0x0002 | 0x0001 | 0x4000, ord("M")))

    @classmethod
    def key_down(cls, virtual_key: int) -> bool:
        """Read a physical key state for the fallback global hotkey poller."""
        return bool(cls.user32.GetAsyncKeyState(int(virtual_key)) & 0x8000)

    @classmethod
    def unregister_hotkey(cls, hwnd: int, hotkey_id: int) -> None:
        del hwnd
        cls.user32.UnregisterHotKey(None, hotkey_id)

    @classmethod
    def click(cls, x: int, y: int) -> None:
        """Click a physical screen coordinate without activating another app."""
        cls.user32.SetCursorPos(int(x), int(y))
        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004
        cls.user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        cls.user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    @classmethod
    def escape(cls) -> None:
        VK_ESCAPE = 0x1B
        KEYEVENTF_KEYUP = 0x0002
        cls.user32.keybd_event(VK_ESCAPE, 0, 0, 0)
        cls.user32.keybd_event(VK_ESCAPE, 0, KEYEVENTF_KEYUP, 0)

    @classmethod
    def activate(cls, hwnd: int) -> None:
        cls.user32.SetForegroundWindow(hwnd)

    @classmethod
    def key_tap(cls, vk: int) -> None:
        KEYEVENTF_KEYUP = 0x0002
        cls.user32.keybd_event(vk, 0, 0, 0)
        cls.user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


class CodexUIA:
    """Small UI Automation adapter for Codex's model picker.

    All actions are performed by control name and pattern.  Model/effort
    switching leaves Speed untouched; the separate switch_speed() method is
    called only when the user explicitly applies a lightning-selected mode.
    """

    def __init__(self, hwnd: int) -> None:
        if comtypes is None or _UIA is None:
            raise RuntimeError("Windows UI Automation 不可用")
        comtypes.CoInitialize()
        self._automation = comtypes.client.CreateObject(_UIA.CUIAutomation)
        self._root = self._automation.ElementFromHandle(hwnd)

    def _all(self) -> Any:
        return self._root.FindAll(
            _UIA.TreeScope_Descendants,
            self._automation.CreateTrueCondition(),
        )

    def _find(self, predicate: Callable[[Any], bool]) -> Any | None:
        elements = self._all()
        for index in range(elements.Length):
            element = elements.GetElement(index)
            if predicate(element):
                return element
        return None

    def _find_wait(
        self,
        predicate: Callable[[Any], bool],
        timeout: float = 2.5,
    ) -> Any | None:
        """Find a UIA element after a menu has had time to rebuild its tree."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                element = self._find(predicate)
            except Exception:
                # Electron can replace the accessibility subtree while a
                # Radix menu opens.  Treat that transient COM error exactly
                # like a missing element and retry against the new tree.
                element = None
            if element is not None:
                return element
            time.sleep(0.12)
        return None

    @staticmethod
    def _name(element: Any) -> str:
        try:
            return str(element.CurrentName or "")
        except Exception:
            return ""

    @staticmethod
    def _type(element: Any) -> int:
        try:
            return int(element.CurrentControlType)
        except Exception:
            return -1

    @staticmethod
    def _is_visible(element: Any) -> bool:
        try:
            return bool(element.CurrentIsEnabled) and not bool(element.CurrentIsOffscreen)
        except Exception:
            # Some Electron accessibility nodes do not expose this optional
            # property.  The name/control-type filters are still sufficient.
            return True

    def _button(self) -> Any:
        button_type = _UIA.UIA_ButtonControlTypeId
        element = self._find_wait(
            lambda item: self._type(item) == button_type
            and self._is_visible(item)
            and self._name(item).startswith((
                "GPT-6 Astra", "GPT-6.1 Sol", "GPT-6 Luna",
                "GPT-5.6 ", "5.6 ", "6 Astra", "6.1 Sol", "6 Luna", "6.0 Astra",
            ))
        )
        if element is None:
            raise RuntimeError("未找到 Codex 模型按钮")
        return element

    def _menu_item(self, prefix: str) -> Any:
        item_type = _UIA.UIA_MenuItemControlTypeId
        element = self._find_wait(
            lambda item: self._type(item) == item_type
            and self._is_visible(item)
            and self._name(item).startswith(prefix)
        )
        if element is None:
            raise RuntimeError(f"未找到 Codex 菜单项：{prefix}")
        return element

    @staticmethod
    def _expand(element: Any) -> None:
        pattern = element.GetCurrentPattern(
            _UIA.UIA_ExpandCollapsePatternId
        ).QueryInterface(_UIA.IUIAutomationExpandCollapsePattern)
        # 0 = Collapsed, 1 = Expanded; avoid re-expanding an already-open menu.
        if int(pattern.CurrentExpandCollapseState) == 0:
            pattern.Expand()
            time.sleep(0.25)

    @staticmethod
    def _collapse(element: Any) -> None:
        pattern = element.GetCurrentPattern(
            _UIA.UIA_ExpandCollapsePatternId
        ).QueryInterface(_UIA.IUIAutomationExpandCollapsePattern)
        if int(pattern.CurrentExpandCollapseState) == 1:
            pattern.Collapse()
            time.sleep(0.25)

    @staticmethod
    def _invoke(element: Any) -> None:
        element.GetCurrentPattern(
            _UIA.UIA_InvokePatternId
        ).QueryInterface(_UIA.IUIAutomationInvokePattern).Invoke()
        time.sleep(0.35)

    def switch_model(self, model: str, effort: str) -> tuple[str, str]:
        """Select one supported model/tier; return (actual_effort, speed)."""
        if self._name(self._button()).startswith("GPT-"):
            return self._switch_current_model(model, effort)
        model_names = {
            "gpt-6.1-sol": "6.1 Sol",
            "gpt-6-luna": "6 Luna",
            "gpt-6-astra": "6 Astra",
        }
        effort_names = {
            ("gpt-6.1-sol", "low"): "低",
            ("gpt-6.1-sol", "medium"): "中",
            ("gpt-6.1-sol", "high"): "高",
            ("gpt-6.1-sol", "xhigh"): "极高",
            ("gpt-6.1-sol", "max"): "最高",
            ("gpt-6-luna", "max"): "最高",
            ("gpt-6-astra", "low"): "低",
            ("gpt-6-astra", "medium"): "中",
            ("gpt-6-astra", "high"): "高",
        }
        model_name = model_names.get(model)
        target_name = effort_names.get((model, effort))
        if model_name is None or target_name is None:
            raise RuntimeError(f"不支持的模型档位：{model}/{effort}")

        # Read the speed before making any model/effort change.  The speed row
        # is not changed by this method; an explicit switch_speed() call is
        # required so a normal card click cannot accidentally alter speed.
        button = self._button()
        self._expand(button)
        initial_speed_row = self._menu_item("速度 ")
        initial_speed = self._name(initial_speed_row).removeprefix("速度 ").strip()
        if not initial_speed:
            raise RuntimeError("无法读取当前速度，已停止自动切换")
        Win32.escape()
        time.sleep(0.2)

        # Model row: open picker -> model submenu -> requested model.
        self._expand(self._button())
        self._expand(self._menu_item("模型 "))
        model_item = self._find_wait(
            lambda item: self._type(item) == _UIA.UIA_MenuItemControlTypeId
            and self._is_visible(item)
            and self._name(item) == model_name
        )
        if model_item is None:
            raise RuntimeError(f"未找到 {model_name} 模型项")
        self._invoke(model_item)
        # Selecting a model may leave the picker open (Radix menu behaviour).
        # Escape closes the submenu/picker without touching the Speed row.
        Win32.escape()
        time.sleep(0.2)
        Win32.escape()
        time.sleep(0.2)

        # Re-open picker and use only the Reasoning menu item.  Speed is still
        # left untouched here; the explicit switch_speed() call below handles
        # Fast/Standard only when the user applies a card's selected mode.
        self._expand(self._button())
        reasoning = self._menu_item("推理强度 ")
        self._expand(reasoning)
        target = self._find_wait(
            lambda item: self._type(item) == _UIA.UIA_MenuItemControlTypeId
            and self._is_visible(item)
            and self._name(item) == target_name
        )
        if target is None:
            raise RuntimeError(f"未找到推理档位：{target_name}")
        self._invoke(target)
        Win32.escape()
        time.sleep(0.2)
        Win32.escape()
        time.sleep(0.2)

        # Read the visible selector and the speed row as postconditions.  The
        # caller reports success only when Codex itself displays the requested
        # tier and the speed value is readable; switch_speed() may change it
        # immediately afterwards when requested by the user.
        button = self._button()
        actual = self._name(button)
        expected = f"{model_name} {target_name}"
        if actual != expected:
            raise RuntimeError(f"Codex 实际显示为“{actual}”，不是“{expected}”")

        self._expand(button)
        final_speed_row = self._menu_item("速度 ")
        final_speed = self._name(final_speed_row).removeprefix("速度 ").strip()
        Win32.escape()
        time.sleep(0.2)
        if final_speed != initial_speed:
            raise RuntimeError(
                f"速度从“{initial_speed}”变为“{final_speed}”，已停止自动切换"
            )
        return target_name, final_speed

    def switch_sol(self, effort: str) -> tuple[str, str]:
        """Backward-compatible adapter used by older launchers/tests."""
        return self.switch_model("gpt-6.1-sol", effort)

    def switch_speed(self, fast: bool) -> str:
        """Select Fast or Standard without touching model/reasoning effort."""
        if self._name(self._button()).startswith("GPT-"):
            self._expand(self._button())
            checkbox = self._speed_checkbox()
            if checkbox is None:
                raise RuntimeError("未找到快速模式复选框")
            toggle = checkbox.GetCurrentPattern(_UIA.UIA_TogglePatternId).QueryInterface(_UIA.IUIAutomationTogglePattern)
            # The accessible name describes the next action. Checked means
            # Fast even when the label changes to 'enable standard mode'.
            desired = int(fast)
            if int(toggle.CurrentToggleState) != desired:
                toggle.Toggle()
                time.sleep(0.25)
            checkbox = self._speed_checkbox()
            toggle = checkbox.GetCurrentPattern(_UIA.UIA_TogglePatternId).QueryInterface(_UIA.IUIAutomationTogglePattern)
            if int(toggle.CurrentToggleState) != desired:
                raise RuntimeError("快速模式校验失败")
            Win32.escape()
            return "快速" if fast else "标准"
        button = self._button()
        self._expand(button)
        speed_row = self._menu_item("速度 ")
        self._expand(speed_row)
        prefix = "快速 " if fast else "标准 "
        target = self._find_wait(
            lambda item: self._type(item) == _UIA.UIA_MenuItemControlTypeId
            and self._is_visible(item)
            and self._name(item).startswith(prefix)
        )
        if target is None:
            raise RuntimeError(f"未找到速度选项：{'快速' if fast else '标准'}")
        self._invoke(target)
        Win32.escape()
        time.sleep(0.2)
        Win32.escape()
        time.sleep(0.2)

        button = self._button()
        self._expand(button)
        final_speed_row = self._menu_item("速度 ")
        final_speed = self._name(final_speed_row).removeprefix("速度 ").strip()
        Win32.escape()
        time.sleep(0.2)
        expected = "快速" if fast else "标准"
        if final_speed != expected:
            raise RuntimeError(f"Codex 实际速度为“{final_speed}”，不是“{expected}”")
        return final_speed

    def _speed_checkbox(self) -> Any:
        checkbox = self._find_wait(lambda e: self._type(e) == 50002
                                  and self._name(e) in ("启用快速模式", "启用标准模式"))
        if checkbox is None:
            raise RuntimeError("未找到速度模式复选框")
        return checkbox

    def _switch_current_model(self, model: str, effort: str) -> tuple[str, str]:
        names = {"gpt-6-astra": "GPT-6 Astra", "gpt-6.1-sol": "GPT-6.1 Sol", "gpt-6-luna": "GPT-6 Luna"}
        tiers = ("low", "medium", "high", "xhigh", "max", "ultra")
        labels = ("低", "中", "高", "极高", "最高", "超高")
        target = names[model]
        index = tiers.index(effort) + 1
        self._expand(self._button())
        selector = self._find_wait(lambda e: self._type(e) == 50011
                                   and self._name(e) in ("Select model", "选择模型")
                                   and self._is_visible(e))
        if selector is None:
            raise RuntimeError("未找到选择模型菜单")
        self._invoke(selector)
        radio = self._find_wait(lambda e: self._type(e) == 50013 and self._name(e) == target)
        if radio is None:
            raise RuntimeError(f"未找到模型：{target}")
        self._invoke(radio)
        Win32.escape()
        time.sleep(0.2)
        Win32.escape()
        time.sleep(0.2)
        self._expand(self._button())
        def position():
            status = self._find_wait(lambda e: self._type(e) == 50020 and self._name(e).startswith(target + " ") and "项，共" in self._name(e))
            match = re.search(r"第\s*(\d+)\s*项，共\s*(\d+)", self._name(status)) if status is not None else None
            if not match:
                raise RuntimeError("无法读取模型强度实际位置")
            return int(match[1]), int(match[2])
        for _ in range(8):
            current, count = position()
            if index > count:
                raise RuntimeError("当前模型没有此强度")
            if current == index:
                break
            self._menu_item("强度").SetFocus()
            Win32.key_tap(0x27 if current < index else 0x25)
            time.sleep(0.15)
            if effort == "ultra":
                # User explicitly chose the left-hand full-access option
                # for the Ultra confirmation dialog.
                confirm = self._find_wait(lambda e: self._type(e) == 50000 and self._name(e) == "使用完整访问权限", timeout=1.0)
                if confirm is not None:
                    self._invoke(confirm)
                    time.sleep(0.2)
                    self._expand(self._button())
        if position()[0] != index:
            raise RuntimeError("模型强度切换校验失败")
        checkbox = self._speed_checkbox()
        toggle = checkbox.GetCurrentPattern(_UIA.UIA_TogglePatternId).QueryInterface(_UIA.IUIAutomationTogglePattern)
        checked = bool(toggle.CurrentToggleState)
        fast = checked
        speed = "快速" if fast else "标准"
        Win32.escape()
        time.sleep(0.2)
        if not self._name(self._button()).startswith(target + " "):
            raise RuntimeError("模型名称校验失败")
        return labels[index - 1], speed


def _looks_like_codex(path: str, _title: str, _class_name: str, process_hint: str) -> bool:
    """Match the desktop Codex process without trusting browser titles.

    A Chrome/Edge window can legitimately have ``ChatGPT`` in its tab/window
    title (for example, the Chrome Web Store listing).  Title/class matching
    therefore creates a false positive and incorrectly keeps the overlay
    above the browser.  The executable path/name is the authoritative signal;
    helper windows are covered by the same Codex installation path.
    """
    path_l = path.lower()
    hint_l = process_hint.lower()
    if "openai.codex" in path_l:
        return True
    if hint_l in {"chatgpt.exe", "codex.exe", "codex-desktop.exe"}:
        return True
    return False


def find_codex_windows() -> list[tuple[int, bool, tuple[int, int, int, int] | None, str]]:
    """Return candidate Codex top-level windows.

    The Windows app is an Electron application and has many renderer/helper
    processes.  Matching the executable path/name plus a non-empty top-level title
    avoids binding to those helper windows.
    """
    candidates: list[tuple[int, bool, tuple[int, int, int, int] | None, str]] = []
    for hwnd in Win32.enum_windows():
        if not Win32.visible(hwnd):
            continue
        title = Win32.window_text(hwnd)
        rect = Win32.rect(hwnd)
        if not title or not rect:
            continue
        left, top, right, bottom = rect
        if right - left < 220 or bottom - top < 180:
            continue
        pid = Win32.pid_for_window(hwnd)
        path = Win32.process_path(pid)
        hint = os.path.basename(path) or ""
        class_name = Win32.class_name(hwnd)
        if _looks_like_codex(path, title, class_name, hint):
            candidates.append((hwnd, Win32.minimized(hwnd), rect, title))
    return candidates


def _codex_process_ids() -> set[int]:
    """Return PIDs for the Codex executable and its Electron helpers."""
    ids: set[int] = set()
    for hwnd in Win32.enum_windows():
        pid = Win32.pid_for_window(hwnd)
        path = Win32.process_path(pid)
        if "openai.codex" in path.lower() or os.path.basename(path).lower() == "chatgpt.exe":
            ids.add(pid)
    return ids


def choose_codex_window() -> tuple[int | None, bool, tuple[int, int, int, int] | None, str]:
    candidates = find_codex_windows()
    if not candidates:
        return None, False, None, "missing"
    # Prefer a titled window with the largest area; Electron can expose more
    # than one top-level window during an update or a restore transition.
    ranked = sorted(
        candidates,
        key=lambda item: ((not item[1]), (item[2][2] - item[2][0]) * (item[2][3] - item[2][1])),
        reverse=True,
    )
    hwnd, minimized, rect, title = ranked[0]
    # The main ChatGPT window can expose a small hidden/auxiliary top-level
    # window after minimization.  Only a normal, non-minimized ChatGPT window
    # counts as running for overlay visibility.
    if all(item[1] for item in candidates):
        return hwnd, True, rect, title
    return hwnd, minimized, rect, title


def _num(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None else None


def _probability(value: Any) -> float | None:
    """Normalize a probability represented as either 0..1 or 0..100."""
    number = _num(value)
    if number is None:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if number > 1:
        number /= 100.0
    if number < 0 or number > 1:
        return None
    return number


def _format_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return "网络不可用"
    if isinstance(exc, TimeoutError):
        return "请求超时"
    text = str(exc).strip().replace("\n", " ")
    return text[:80] if text else exc.__class__.__name__


def fetch_metrics(api_url: str) -> FetchResult:
    fetched_at = datetime.now(timezone.utc)
    last_error: Exception | None = None
    payload: dict[str, Any] | None = None

    # The live endpoint can briefly return 5xx while the site's data job is
    # refreshing.  Keep retrying it, then use the same published snapshot that
    # the Codex Radar webpage uses so the overlay does not go blank.
    sources = ((api_url, 3), (DEFAULT_FALLBACK_URL, 1))
    used_fallback = False
    for source_index, (source_url, attempts) in enumerate(sources):
        for attempt in range(attempts):
            try:
                request = urllib.request.Request(
                    source_url,
                    headers={
                        "Accept": "application/json",
                        "Cache-Control": "no-cache",
                        "User-Agent": "CodexRadarMonitor/1.0",
                    },
                    method="GET",
                )
                with urllib.request.urlopen(request, timeout=15) as response:
                    raw = response.read()
                decoded = json.loads(raw.decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise ValueError("返回数据格式不正确")
                if not isinstance(decoded.get("points"), list):
                    raise ValueError("接口缺少 points 数据")
                payload = decoded
                break
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                last_error = exc
                if attempt < attempts - 1:
                    time.sleep(0.7 * (2**attempt))
        if payload is not None:
            used_fallback = source_index > 0
            break
    if payload is None:
        return FetchResult({}, None, fetched_at, _format_error(last_error or RuntimeError("请求失败")))

    raw_points = payload.get("points")
    if not isinstance(raw_points, list):
        return FetchResult({}, None, fetched_at, "接口缺少 points 数据")

    observed_at = payload.get("source_updated_at")
    metrics = parse_radar_metrics(raw_points, str(observed_at) if observed_at else None)
    return FetchResult(metrics, str(observed_at) if observed_at else None, fetched_at, None, used_fallback)


def fetch_fast_radar() -> dict[str, FastRadarMetric]:
    """Fetch the published Fast Radar timing comparison.

    Fast Radar is a separate public feed from the intelligence-efficiency
    endpoint.  It currently reports family-level Standard/Fast E2E timings
    for Sol, Terra and Luna; there is no DeepSeek row and no per-effort price.
    Missing/invalid data is simply omitted so the card can show a clear dash.
    """
    request = urllib.request.Request(
        FAST_RADAR_URL,
        headers={"Accept": "application/json", "User-Agent": "CodexRadarMonitor/1.0"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not isinstance(body, dict) or not isinstance(body.get("runs"), list):
        raise ValueError("Fast Radar 数据格式不正确")
    latest: dict[str, Any] | None = None
    latest_key = ""
    for item in body["runs"]:
        if not isinstance(item, dict) or not isinstance(item.get("models"), dict):
            continue
        measured = str(item.get("measured_at") or "")
        if measured >= latest_key:
            latest_key = measured
            latest = item
    if latest is None:
        return {}
    result: dict[str, FastRadarMetric] = {}
    for family in ("sol", "terra", "luna"):
        models = latest["models"].get(family)
        if not isinstance(models, dict):
            continue
        standard = models.get("standard")
        fast = models.get("fast")
        if not isinstance(standard, dict) or not isinstance(fast, dict):
            continue
        standard_e2e = _num(standard.get("e2e_seconds"))
        fast_e2e = _num(fast.get("e2e_seconds"))
        acceleration = None
        if standard_e2e is not None and fast_e2e is not None and fast_e2e > 0:
            acceleration = standard_e2e / fast_e2e
        result[family] = FastRadarMetric(family, acceleration, latest_key or None)
    return result


def parse_reset_monitor(page: str, now: datetime | None = None) -> ResetForecast:
    """Parse public server-rendered final values, never animated zeroes."""
    class Fields(HTMLParser):
        def __init__(self):
            super().__init__()
            self.values = {}
        def handle_starttag(self, tag, attrs):
            fields = dict(attrs)
            key = fields.get("data-testid", "")
            if key in {"probability-ring-24h", "probability-ring-48h"}:
                value = float(fields["data-target-value"])
                if not math.isfinite(value) or not 0 <= value <= 100 or key in self.values:
                    raise ValueError("重置预测值无效或重复")
                self.values[key] = value / 100
    parser = Fields()
    parser.feed(page)
    values = parser.values
    if len(values) != 2:
        raise ValueError("codexreset.org 缺少最终概率数据")
    if values["probability-ring-48h"] < values["probability-ring-24h"]:
        raise ValueError("重置预测时间窗口不一致")
    freshness = page.split("Monitor freshness</h2>", 1)
    match = re.search(r'<time\b[^>]*datetime="([^"]+)"', freshness[1][:2500], re.I) if len(freshness) == 2 else None
    if not match:
        raise ValueError("codexreset.org 缺少源检查时间")
    timestamp = datetime.fromisoformat(match[1].replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("源检查时间缺少时区")
    age = ((now or datetime.now(timezone.utc)) - timestamp).total_seconds()
    return ResetForecast(values["probability-ring-24h"], values["probability-ring-48h"],
                         "codexreset.org 实验性预测；非官方承诺", match[1], age > 7200 or age < -300)


def fetch_reset_observatory() -> ResetForecast:
    """Fetch Codex Reset Monitor; old name retained for local callers."""
    request = urllib.request.Request(
        RESET_OBSERVATORY_URL,
        headers={
            "Accept": "text/html",
            "Cache-Control": "no-cache",
            "User-Agent": "Mozilla/5.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        return parse_reset_monitor(response.read().decode("utf-8"))


def _hermes_executable() -> str | None:
    """Locate Hermes without assuming a particular user profile or PATH."""
    candidates: list[str] = []
    configured = os.environ.get(HERMES_EXECUTABLE_ENV, "").strip()
    if configured:
        candidates.append(configured)
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(
            os.path.join(
                local_app_data,
                "hermes",
                "hermes-agent",
                "venv",
                "Scripts",
                "hermes.exe",
            )
        )
    for command in ("hermes.exe", "hermes"):
        found = shutil.which(command)
        if found:
            candidates.append(found)

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        normalized = os.path.normcase(os.path.abspath(candidate))
        if normalized in seen:
            continue
        seen.add(normalized)
        if os.path.isfile(candidate):
            return candidate
    return None


def _hermes_feishu_target() -> str:
    """Return the Hermes target; ``feishu`` resolves to its configured home."""
    target = os.environ.get(HERMES_FEISHU_TARGET_ENV, "").strip()
    return target or DEFAULT_HERMES_FEISHU_TARGET


def _validate_hermes_feishu_target(target: str) -> str:
    if not target.lower().startswith("feishu") or any(char in target for char in "\r\n\x00"):
        raise ValueError(f"{HERMES_FEISHU_TARGET_ENV} 目标无效")
    return target


def _feishu_configuration_status() -> str:
    """Return a non-secret Hermes/Feishu status string for the settings dialog."""
    if _hermes_executable() is None:
        return "未找到 Hermes"
    target = _hermes_feishu_target()
    try:
        _validate_hermes_feishu_target(target)
    except ValueError:
        return "目标无效"
    return f"Hermes 可用（目标 {target}）"


def _format_feishu_probability(value: float | None) -> str:
    if value is None:
        return "—"
    percent = value * 100
    if percent.is_integer():
        return f"{int(percent)}%"
    return f"{percent:.1f}%"


def _format_feishu_updated_at(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text[:80]


def _reset_alert_horizons(forecast: ResetForecast) -> tuple[str, ...]:
    """Return the horizons whose probability is strictly above 90%."""
    triggered: list[str] = []
    if forecast.stale:
        return ()
    if forecast.probability24h is not None and forecast.probability24h > RESET_ALERT_THRESHOLD:
        triggered.append("24h")
    if forecast.probability48h is not None and forecast.probability48h > RESET_ALERT_THRESHOLD:
        triggered.append("48h")
    return tuple(triggered)


def build_feishu_reset_message(forecast: ResetForecast) -> str | None:
    """Build the text Hermes will deliver, or ``None`` below the threshold."""
    horizons = _reset_alert_horizons(forecast)
    if not horizons:
        return None

    lines = [
        "【Codex Reset Monitor 预测提醒】",
        "来源：https://codexreset.org/（实验性预测，非官方确认）",
        f"触发：{'、'.join(horizons)} 重置概率超过 90%",
        f"24h 重置概率：{_format_feishu_probability(forecast.probability24h)}",
        f"48h 重置概率：{_format_feishu_probability(forecast.probability48h)}",
    ]
    updated_at = _format_feishu_updated_at(forecast.updated_at)
    if updated_at:
        lines.append(f"来源检查时间：{updated_at}")
    if forecast.stale:
        lines.append("数据状态：来源标记为过期，请复核")
    return "\n".join(lines)


def send_feishu_reset_alert(forecast: ResetForecast) -> bool:
    """Send one reset alert through Hermes' configured Feishu adapter."""
    message = build_feishu_reset_message(forecast)
    if message is None:
        return False

    executable = _hermes_executable()
    if executable is None:
        raise RuntimeError("未找到 Hermes 可执行文件")
    target = _validate_hermes_feishu_target(_hermes_feishu_target())

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        completed = subprocess.run(
            [executable, "send", "--to", target, "--quiet", message],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=HERMES_SEND_TIMEOUT_SECONDS,
            creationflags=creation_flags,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Hermes 可执行文件无法启动") from exc
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("Hermes 飞书发送超时") from exc
    if completed.returncode != 0:
        raise RuntimeError(f"Hermes 飞书发送失败（退出码 {completed.returncode}）")
    return True


class ModelCard(tk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        spec: tuple[str, str, str, str],
        on_click: Callable[[], None] | None = None,
        on_speed_click: Callable[[bool], None] | None = None,
    ) -> None:
        model, effort, label, tone = spec
        self.model = model
        self.effort = effort
        self.label = label
        self._label_text = label
        self.tone = tone
        self._on_click = on_click
        self._on_speed_click = on_speed_click
        self._fast_enabled = False
        self._compact = False
        self._aa_cost: float | None = None
        self._standard_metric: Metric | None = None
        self._fast_metric: Metric | None = None
        self.fast_radar_metric: FastRadarMetric | None = None
        self._accent = COLORS[tone]
        self._background = COLORS[f"{tone}_bg"]
        self._border = COLORS[f"{tone}_border"]

        super().__init__(
            master,
            bg=self._background,
            highlightthickness=1,
            highlightbackground=self._border,
            highlightcolor=self._accent,
            bd=0,
        )
        self.grid_propagate(False)
        # The card's direct children are managed by pack(), so disabling only
        # grid propagation does not enforce the requested preset dimensions.
        self.pack_propagate(False)
        self.configure(width=232, height=112, cursor="hand2" if on_click else "arrow")

        self._top = tk.Frame(self, bg=self._background, height=4)
        self._top.pack(fill="x", side="top")
        self._top.configure(bg=self._accent)

        body = tk.Frame(self, bg=self._background)
        body.pack(fill="both", expand=True, padx=6, pady=(3, 4))
        self.body = body
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0, minsize=45)
        body.grid_columnconfigure(2, weight=0, minsize=22)
        body.grid_rowconfigure(0, minsize=18)

        self.label_var = tk.StringVar(value=label)
        self.iq_var = tk.StringVar(value="—")
        self.samples_var = tk.StringVar(value="—")
        self.cost_var = tk.StringVar(value="$—")
        self.time_var = tk.StringVar(value="—")
        self.benchmark_time_var = tk.StringVar(value="")

        self.label_widget = tk.Label(
            body,
            textvariable=self.label_var,
            bg=self._background,
            fg=COLORS["text"],
            font=("Segoe UI Semibold", 7),
            anchor="w",
        )
        self.label_widget.grid(row=0, column=0, sticky="w")
        self.samples_widget = tk.Label(
            body,
            textvariable=self.samples_var,
            bg=self._background,
            fg=self._accent,
            font=("Segoe UI", 7, "bold"),
            anchor="e",
        )
        self.samples_widget.grid(row=0, column=1, sticky="e")

        # Draw the lightning glyph rather than relying on U+26A1 font
        # fallback.  On some Windows font configurations that character is
        # rendered as a tiny diagonal mark or a missing-glyph box.
        self.speed_button = tk.Canvas(
            body,
            width=20,
            height=20,
            bg=self._background,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._speed_polygon = self.speed_button.create_polygon(
            12, 1, 5, 10, 9, 10, 6, 19, 16, 8, 12, 8, 15, 1,
            fill=COLORS["muted"],
            outline="",
        )
        self.speed_button.bind(
            "<Button-1>",
            lambda _event: (self._toggle_fast(), "break")[1],
            add="+",
        )
        self.speed_button.grid(row=0, column=2, sticky="ne", padx=(0, 1), pady=(0, 0))

        self.iq_widget = tk.Label(
            body,
            textvariable=self.iq_var,
            bg=self._background,
            fg=self._accent,
            font=("Segoe UI", 18, "bold"),
            anchor="w",
        )
        self.iq_widget.grid(row=1, column=0, rowspan=2, sticky="sw", pady=(1, 8))

        side = tk.Frame(body, bg=self._background)
        side.grid(row=1, column=1, columnspan=2, rowspan=2, sticky="nsew", padx=(4, 0))
        self.side = side
        self.cost_caption = tk.Label(
            side, text="测评均价", bg=self._background,
            fg=COLORS["muted"], font=("Segoe UI", -10),
            anchor="e", padx=0, pady=0,
        )
        self.cost_caption.pack(fill="x")
        self.cost_widget = tk.Label(
            side,
            textvariable=self.cost_var,
            bg=self._background,
            fg=self._accent,
            font=("Segoe UI Semibold", 11),
            anchor="e",
        )
        self.cost_widget.pack(fill="x")
        self.time_widget = tk.Label(
            side,
            textvariable=self.time_var,
            bg=self._background,
            fg=COLORS["text"],
            font=("Segoe UI", 10),
            anchor="e",
        )
        self.time_widget.pack(fill="x", pady=(4, 0))
        self.benchmark_time_widget = tk.Label(
            body, textvariable=self.benchmark_time_var, bg=self._background,
            fg=COLORS["muted"], font=("Segoe UI", -9), anchor="w", padx=0, pady=0,
        )
        self.benchmark_time_widget.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 0))

        if on_click is not None:
            self._bind_click_recursive(self)
            self.bind("<Enter>", self._hover_on, add="+")
            self.bind("<Leave>", self._hover_off, add="+")
        # The lightning button is its own target.  Bind card clicks only to
        # the content widgets so clicking the button never invokes the model
        # switch callback as a side effect.
        self.speed_button.bind("<Enter>", self._speed_hover_on, add="+")
        self.speed_button.bind("<Leave>", self._speed_hover_off, add="+")

    def _bind_click_recursive(self, widget: tk.Misc) -> None:
        # The lightning control has its own command.  Do not attach the card
        # model-switch binding to it, otherwise one click would toggle Fast
        # and also switch the reasoning model underneath the user.
        if widget is self.speed_button:
            return
        widget.bind("<Button-1>", self._handle_click, add="+")
        for child in widget.winfo_children():
            self._bind_click_recursive(child)

    def _handle_click(self, _event: tk.Event) -> str:
        if self._on_click is not None:
            self._on_click()
        return "break"

    def _toggle_fast(self) -> None:
        self._fast_enabled = not self._fast_enabled
        self._set_speed_color(COLORS["error"] if self._fast_enabled else COLORS["muted"])
        self._refresh_display()
        # This control is deliberately display-only.  The user can preview
        # the Fast/Standard estimate first, then click elsewhere on the card
        # to apply that mode to Codex.  That prevents an accidental lightning
        # click from changing the active conversation model.

    def _speed_hover_on(self, _event: tk.Event) -> None:
        self._set_speed_color(COLORS["error"] if self._fast_enabled else self._accent)

    def _speed_hover_off(self, _event: tk.Event) -> None:
        self._set_speed_color(COLORS["error"] if self._fast_enabled else COLORS["muted"])

    def _set_speed_color(self, color: str) -> None:
        self.speed_button.itemconfigure(self._speed_polygon, fill=color)

    def _hover_on(self, _event: tk.Event) -> None:
        if self._on_click is not None:
            self.configure(highlightbackground=self._accent)

    def _hover_off(self, _event: tk.Event) -> None:
        if self._on_click is not None:
            self.configure(highlightbackground=self._border)

    def set_metric(self, metric: Metric | None, *, fast: bool = False) -> None:
        if fast:
            self._fast_metric = metric
        else:
            self._standard_metric = metric
        self._refresh_display()

    def set_fast_radar(self, metric: FastRadarMetric | None) -> None:
        """Store family speed data without replacing standard IQ/cost data."""
        self.fast_radar_metric = metric
        self._refresh_display()

    def _refresh_display(self) -> None:
        self.cost_caption.configure(text="AA成本/题")
        standard = self._standard_metric
        # Source timestamps are retained internally but not shown in the UI.
        self.benchmark_time_var.set("")
        self.benchmark_time_widget.grid_remove()
        rate = None if self._fast_enabled and standard is not None and standard.source == "aa" else self._aa_cost
        multiplier = fast_cost_multiplier(self.model) if self._fast_enabled else 1.0
        self.cost_var.set(("≈" if self._fast_enabled else "") + f"${rate * multiplier:.2f}" if rate is not None
                          else "$—")
        if standard is None:
            self.iq_var.set("—")
            self.time_var.set("—")
            self._refresh_sample_indicator()
            return
        # AA's published Intelligence Index is not a Radar IQ aggregate.
        # Legacy Radar helper behavior remains sample-gated for regression tests.
        self.iq_var.set(("≈" if standard.estimated else "") + f"{standard.iq:.1f}" if is_iq_score_displayable(standard) else "—")
        if self._fast_enabled:
            metric = self._fast_metric
            if metric is None:
                self.time_var.set("—")
                self._refresh_sample_indicator("快速无实测")
                return
            self.time_var.set("—" if metric.minutes is None else f"≈{metric.minutes:.1f} 分" if metric.estimated else f"{metric.minutes:.0f} 分钟")
            self._refresh_sample_indicator("快速估算" if metric.estimated else "快速")
        else:
            metric = self._standard_metric
            self.time_var.set("—" if metric.minutes is None else f"{metric.minutes:.1f} 分钟")
            self._refresh_sample_indicator()

    def _refresh_sample_indicator(self, fast_label: str | None = None) -> None:
        standard = self._standard_metric
        below_iq_threshold = standard is not None and not metric_has_sufficient_samples(standard)
        if standard is None:
            self.samples_var.set(fast_label or ("快速无实测" if self._fast_enabled else "无数据"))
        elif standard.source == "aa":
            self.samples_var.set(("AA" if not self._fast_enabled else "AA·标准") + ("*" if standard.stale else ""))
        elif standard.samples is None:
            self.samples_var.set("样本数未知")
        else:
            self.samples_var.set(f"N={standard.samples}")
        self.samples_widget.configure(fg=COLORS["warn"] if below_iq_threshold or (standard is not None and standard.stale) else COLORS["muted"])
        if self._compact:
            self.label_widget.grid_configure(column=0, columnspan=1, sticky="w", padx=0)
            self.samples_widget.grid()
            self.samples_widget.grid_configure(row=0, column=1, sticky="e")
            self.label_widget.configure(font=("Segoe UI Semibold", -10))
            self.samples_widget.configure(font=("Segoe UI", -9, "bold"))
        else:
            self.label_widget.grid_configure(column=0, columnspan=1, sticky="w", padx=0)
            self.samples_widget.grid()
            self.samples_widget.grid_configure(row=0, column=1, sticky="e")
            self.label_widget.configure(font=("Segoe UI Semibold", -13))
            self.samples_widget.configure(font=("Segoe UI", -13, "bold"))

    def set_size(self, width: int, height: int, scale: float) -> None:
        compact = width < 232
        self._compact = compact
        side_width = 62
        self.configure(width=width, height=height)
        self._top.configure(height=max(3, round(4 * scale)))
        self.body.pack_configure(
            padx=max(4, round(6 * scale)),
            pady=(max(2, round(3 * scale)), max(3, round(4 * scale))),
        )
        self.body.grid_columnconfigure(0, weight=1, minsize=0)
        speed_width = max(20, round(22 * scale))
        self.body.grid_columnconfigure(1, weight=0, minsize=max(38, side_width - speed_width))
        self.body.grid_columnconfigure(2, weight=0, minsize=speed_width)
        self.side.grid_configure(padx=(max(3, round(4 * scale)), 0))
        self.cost_caption.pack_configure(pady=0)
        label_text = self._label_text
        if compact and self.model in {SOL61_MODEL, "gpt-6-sol", "gpt-5.6-luna"}:
            label_text = label_text.removeprefix("GPT-")
        self.label_var.set(label_text)
        if compact:
            # Keep the sample badge visible beside the model name in compact
            # layouts so every third-party score has context.
            self.label_widget.grid_configure(column=0, columnspan=1, sticky="w", padx=0)
            self.samples_widget.grid()
            self.samples_widget.grid_configure(row=0, column=1, sticky="e")
            self.samples_widget.configure(font=("Segoe UI", -9, "bold"))
            self.label_widget.configure(font=("Segoe UI Semibold", -10))
        else:
            self.label_widget.grid_configure(column=0, columnspan=1, sticky="w", padx=0)
            self.samples_widget.grid()
            self.samples_widget.grid_configure(row=0, column=1, sticky="e")
        self.label_widget.configure(
            # Negative Tk font sizes are pixels, not points.  Compact cards
            # have fixed pixel widths, so pixel fonts prevent Windows display
            # scaling from making their contents overflow each card.
            font=("Segoe UI Semibold", -10 if compact else -13),
            wraplength=max(100, width - 34) if compact else max(92, width - side_width - 16),
            height=1,
            justify="left",
            anchor="w",
        )
        self.samples_widget.configure(font=("Segoe UI", -9 if compact else -13, "bold"))
        speed_size = max(18, round(20 * scale))
        self.speed_button.configure(width=speed_size, height=speed_size)
        self.iq_widget.configure(
            font=("Segoe UI", -32 if compact else -34, "bold"),
            anchor="w",
        )
        self.iq_widget.grid_configure(pady=(max(1, round(scale)), max(5, round(8 * scale))))
        self.cost_widget.configure(
            font=("Segoe UI Semibold", -18),
            pady=0,
            anchor="e",
        )
        self.time_widget.configure(
            font=("Segoe UI", -17),
            pady=0,
            anchor="e",
        )
        self.time_widget.pack_configure(pady=(0, 0))
        self.benchmark_time_widget.configure(font=("Segoe UI", -9 if compact else -10))
        self._refresh_display()


class OverlayApp:
    HOTKEY_ID = 9101

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.api_url = args.api_url
        self.refresh_ms = args.interval_ms
        Win32.enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title("Codex 模型监控")
        self.root.overrideredirect(True)
        self.root.configure(bg=COLORS["window"])
        # This overlay belongs visually to Codex, not to the whole desktop.
        # It is raised only while Codex (or the monitor itself) is active, so
        # another application can naturally cover it.
        self.root.attributes("-topmost", False)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        # winfo_id() can be the Tk child wrapper.  Resolve its real Win32
        # top-level before owner/z-order operations.
        self.root.update_idletasks()
        tk_hwnd = int(self.root.winfo_id())
        GA_ROOT = 2
        self._hwnd = int(Win32.user32.GetAncestor(tk_hwnd, GA_ROOT)) or tk_hwnd
        self._user_hidden = False
        self._codex_state = "missing"
        self._codex_hwnd: int | None = None
        self._codex_rect: tuple[int, int, int, int] | None = None
        self._codex_miss_streak = 0
        self._last_fetch_monotonic = time.monotonic()
        self._next_fetch_deadline = self._last_fetch_monotonic
        self._last_result: FetchResult | None = None
        self._data_status_text = "正在等待首次数据…"
        self._status_restore_job: str | None = None
        self._settings_window: tk.Toplevel | None = None
        self._size_preset = "tiny"
        self._layout_orientation = "horizontal"
        self._selected_models = {f"{model}/{effort}" for model, effort, *_ in MODEL_SPECS}
        self._cached_metrics: dict[tuple[str, str], Metric] = {}
        self._cached_fast_radar: dict[str, FastRadarMetric] = {}
        self._cached_reset_forecast: ResetForecast | None = None
        self._last_reset_alert_sent_at: float | None = None
        self._feishu_alert_pending = False
        self._feishu_alert_lock = threading.Lock()
        self._fetching = False
        self._switch_lock = threading.Lock()
        self._closed = False
        self._queue: queue.Queue[FetchResult] = queue.Queue()
        self._dragging = False
        self._drag_start: tuple[int, int, int, int] | None = None
        self._manual_offset: tuple[int, int] | None = None
        self._settings_path = _settings_file_path()
        self._settings_persistence_ready = False
        self._load_persisted_state()
        self._fallback_hotkey_down = False
        self._hotkey_thread_stop = threading.Event()
        self._hotkey_thread: threading.Thread | None = None

        self._build_ui()
        # _build_ui() calls _apply_size() once to size the initial widgets.
        # Do not let that construction pass overwrite the values just loaded.
        self._settings_persistence_ready = True
        self._save_persisted_state()

        self.root.bind("<Button-3>", self._context_menu, add="+")
        self.root.bind("<Escape>", lambda _event: self.user_hide(), add="+")

        self.hotkey_var.set("Ctrl+Alt+M 显示/隐藏")
        self._start_hotkey_thread()

        self.root.withdraw()
        # Dispatch a fresh fetch during initialization, before any window
        # polling callbacks. Watchdog restarts follow the exact same path.
        self._schedule_fetch()
        self.root.after(0, self._poll_codex)
        self.root.after(0, self._consume_fetch_results)
        self.root.after(HOTKEY_POLL_MS, self._poll_hotkey)

    @staticmethod
    def _valid_offset(value: Any) -> tuple[int, int] | None:
        """Validate a persisted relative position, rejecting unsafe values."""
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return None
        if any(type(item) is not int or abs(item) > MAX_MANUAL_OFFSET for item in value):
            return None
        return int(value[0]), int(value[1])

    def _load_persisted_state(self) -> None:
        """Load overlay state, silently retaining defaults for bad data."""
        try:
            with open(self._settings_path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        # Require the explicit schema marker and version so a future format
        # cannot accidentally be interpreted as the current one.
        if payload.get("schema") != SETTINGS_SCHEMA or type(payload.get("version")) is not int or payload.get("version") != SETTINGS_VERSION:
            return

        size_value = payload.get("size_preset", payload.get("size"))
        if isinstance(size_value, str) and size_value in SIZE_PRESETS:
            self._size_preset = size_value

        orientation_value = payload.get("layout_orientation", payload.get("orientation"))
        selected = payload.get("selected_models")
        if isinstance(selected, list):
            migrated_selected: set[str] = set()
            for item in selected:
                if not isinstance(item, str):
                    continue
                model, separator, effort = item.partition("/")
                if separator:
                    model = LEGACY_MODEL_ID_MIGRATIONS.get(model, model)
                    migrated_selected.add(f"{model}/{effort}")
            valid = self._selected_models.intersection(migrated_selected)
            if any(isinstance(item, str) and item.partition("/")[0] == "gpt-5.6-sol" for item in selected):
                valid.update(f"{SOL61_MODEL}/{effort}" for effort in SOL61_EFFORTS)
            if valid:
                self._selected_models = valid
        if isinstance(orientation_value, str) and orientation_value in {"horizontal", "vertical"}:
            self._layout_orientation = orientation_value

        offset_value = payload.get("manual_offset", payload.get("offset"))
        if offset_value is None:
            self._manual_offset = None
        else:
            self._manual_offset = self._valid_offset(offset_value)

        alert_value = payload.get("feishu_last_alert_at")
        if (
            type(alert_value) in (int, float)
            and alert_value >= 0
            and alert_value == alert_value
            and alert_value != float("inf")
            and alert_value != float("-inf")
        ):
            self._last_reset_alert_sent_at = float(alert_value)

    def _save_persisted_state(self) -> None:
        """Persist overlay state atomically; settings failures never break UI."""
        temporary_path: str | None = None
        try:
            size_value = getattr(self, "_size_preset", "tiny")
            size_preset = size_value if isinstance(size_value, str) and size_value in SIZE_PRESETS else "tiny"
            orientation_value = getattr(self, "_layout_orientation", "horizontal")
            orientation = orientation_value if isinstance(orientation_value, str) and orientation_value in {"horizontal", "vertical"} else "horizontal"
            offset = self._valid_offset(getattr(self, "_manual_offset", None))
            payload = {
                "schema": SETTINGS_SCHEMA,
                "version": SETTINGS_VERSION,
                "size_preset": size_preset,
                "layout_orientation": orientation,
                "selected_models": sorted(self._selected_models),
                "manual_offset": list(offset) if offset is not None else None,
                "feishu_last_alert_at": (
                    float(self._last_reset_alert_sent_at)
                    if isinstance(getattr(self, "_last_reset_alert_sent_at", None), (int, float))
                    else None
                ),
            }
            directory = os.path.dirname(os.fspath(self._settings_path))
            if not directory:
                return
            os.makedirs(directory, exist_ok=True)
            descriptor, temporary_path = tempfile.mkstemp(
                prefix=f".{SETTINGS_FILE_NAME}.",
                suffix=".tmp",
                dir=directory,
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self._settings_path)
            temporary_path = None
        except Exception:
            # The monitor is still useful when the profile directory is
            # unavailable (for example, during logoff or a read-only profile).
            pass
        finally:
            if temporary_path:
                try:
                    os.unlink(temporary_path)
                except OSError:
                    pass

    def _build_ui(self) -> None:
        outer = tk.Frame(
            self.root,
            bg=COLORS["window"],
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        outer.pack(fill="both", expand=True)
        self.outer = outer

        # The title/status strip is intentionally omitted to keep the overlay
        # compact.  The footer remains a drag handle, while right-clicking
        # anywhere on the overlay still opens the action menu.
        self.header_status_var = tk.StringVar(value="等待 Codex")

        cards = tk.Frame(outer, bg=COLORS["window"])
        # Keep only a one-pixel breathing room below the cards; the footer
        # owns the remaining compact separator space.
        cards.pack(fill="both", expand=True, padx=7, pady=(2, 1))
        self.cards_frame = cards
        cards.configure(width=len(MODEL_SPECS) * 236, height=112 + 4)
        cards.grid_propagate(False)
        cards.grid_rowconfigure(0, minsize=112, weight=0)
        for index in range(len(MODEL_SPECS)):
            cards.grid_columnconfigure(index, weight=1, minsize=232)
        self.cards: list[ModelCard] = []
        for index, spec in enumerate(MODEL_SPECS):
            model, effort, _label, _tone = spec
            speed_callback = lambda enabled, model=model, effort=effort: self.switch_speed(model, effort, enabled)
            card = ModelCard(cards, spec, None, speed_callback)
            if model in {"gpt-6.1-sol", "gpt-6-luna", "gpt-6-astra"}:
                # The card callback reads the lightning state at click time,
                # so a normal card click follows the currently displayed mode.
                card._on_click = lambda card=card: self.switch_codex(
                    card.model, card.effort, card._fast_enabled
                )
                card.configure(cursor="hand2")
                card._bind_click_recursive(card)
                card.bind("<Enter>", card._hover_on, add="+")
                card.bind("<Leave>", card._hover_off, add="+")
            card.grid(row=0, column=index, padx=2, pady=2, sticky="nsew")
            self.cards.append(card)

        footer = tk.Frame(outer, bg=COLORS["panel_alt"], height=22, cursor="fleur")
        footer.pack(fill="x")
        footer.pack_propagate(False)
        footer.grid_propagate(False)
        self.footer = footer
        self.status_var = tk.StringVar(value="正在等待 Codex…")
        status_label = tk.Label(
            footer,
            textvariable=self.status_var,
            bg=COLORS["panel_alt"],
            fg=COLORS["muted"],
            font=("Segoe UI", -12),
            anchor="w",
            cursor="fleur",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        status_label.pack(side="left", padx=(10, 0))
        self.status_label = status_label
        self.reset_var = tk.StringVar(value="重置24h — · 48h —")
        reset_label = tk.Label(
            footer,
            textvariable=self.reset_var,
            bg=COLORS["panel_alt"],
            fg=COLORS["warn"],
            font=("Segoe UI", -12),
            anchor="w",
            cursor="fleur",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        reset_label.pack(side="left", padx=(12, 0))
        self.reset_label = reset_label
        self.next_var = tk.StringVar(value="下次 10:00")
        next_label = tk.Label(
            footer,
            textvariable=self.next_var,
            bg=COLORS["panel_alt"],
            fg=COLORS["text"],
            font=("Segoe UI Semibold", -12),
            anchor="e",
            cursor="fleur",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        next_label.pack(side="right", padx=(0, 10))
        self.next_label = next_label
        settings_button = tk.Button(
            footer,
            text="⚙",
            command=self._open_settings,
            bg=COLORS["panel_alt"],
            fg=COLORS["text"],
            activebackground=COLORS["border"],
            activeforeground=COLORS["text"],
            relief="flat",
            bd=0,
            padx=4,
            pady=0,
            font=("Segoe UI Symbol", -12),
            highlightthickness=0,
            cursor="hand2",
        )
        settings_button.pack(side="right", padx=(0, 8))
        self.settings_button = settings_button
        self.hotkey_var = tk.StringVar(value="")
        hotkey_label = tk.Label(
            footer,
            textvariable=self.hotkey_var,
            bg=COLORS["panel_alt"],
            fg=COLORS["dim"],
            font=("Segoe UI", -12),
            anchor="e",
            cursor="fleur",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        hotkey_label.pack(side="right", padx=(0, 14))
        self.hotkey_label = hotkey_label
        for drag_widget in (footer, status_label, reset_label, next_label, hotkey_label):
            drag_widget.bind("<ButtonPress-1>", self._drag_begin, add="+")
            drag_widget.bind("<B1-Motion>", self._drag_motion, add="+")
            drag_widget.bind("<ButtonRelease-1>", self._drag_end, add="+")

        # Apply the preset once during construction as well so the initial
        # geometry and footer font match the selected preset immediately.
        self._apply_size(self._size_preset)

    def _open_settings(self) -> None:
        if self._settings_window is not None and self._settings_window.winfo_exists():
            self._settings_window.lift()
            return
        window = tk.Toplevel(self.root)
        self._settings_window = window
        window.title("监控设置")
        window.configure(bg=COLORS["panel"])
        window.resizable(False, False)
        window.transient(self.root)
        tk.Button(window, text="选择显示的模型…", command=self._open_model_selection,
                  bg=COLORS["border"], fg=COLORS["text"], relief="flat").pack(fill="x", padx=14, pady=(12, 0))
        tk.Label(
            window,
            text="版面大小",
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Segoe UI Semibold", 10),
        ).pack(anchor="w", padx=14, pady=(12, 6))
        choice = tk.StringVar(value=self._size_preset)
        for key, (_width, _height, label) in SIZE_PRESETS.items():
            tk.Radiobutton(
                window,
                text=label,
                value=key,
                variable=choice,
                command=lambda selected=key: self._apply_size(selected),
                bg=COLORS["panel"],
                fg=COLORS["text"],
                selectcolor=COLORS["panel_alt"],
                activebackground=COLORS["panel"],
                activeforeground=COLORS["text"],
                anchor="w",
            ).pack(fill="x", padx=12, pady=2)
        tk.Label(
            window,
            text="排列方式",
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Segoe UI Semibold", 10),
        ).pack(anchor="w", padx=14, pady=(12, 6))
        layout_choice = tk.StringVar(value=self._layout_orientation)
        for key, label in (("horizontal", "横向"), ("vertical", "竖向")):
            tk.Radiobutton(
                window,
                text=label,
                value=key,
                variable=layout_choice,
                command=lambda selected=key: self._apply_layout_orientation(selected),
                bg=COLORS["panel"],
                fg=COLORS["text"],
                selectcolor=COLORS["panel_alt"],
                activebackground=COLORS["panel"],
                activeforeground=COLORS["text"],
                anchor="w",
            ).pack(fill="x", padx=12, pady=2)
        tk.Label(
            window,
            text=(
                "全部模型指标来自 Artificial Analysis 公开模型页，每10分钟抓取。\n"
                "AA智力指数：第三方基准指数，不是 IQ，也不是 OpenAI 官方评分；与原 Radar 分数不可直接比较。\n"
                "AA成本/题：Intelligence Index 每题加权美元成本，不是你的实际账单。\n"
                "分钟：AA 每题加权解码时间，不含首 token 等待和其他开销，不是 Codex 整项任务耗时。\n"
                "只读取精确模型和推理档位；AA 未提供的指标显示 —，不使用 Radar 或其他档位补值。\n"
                "闪电模式没有 AA 独立实测成本和时间，显示 —；智力指数仍标注 AA·标准。\n"
                "抓取时间不等于评测日期；AA 未公开日期时不会编造更新时间。\n\n"
                "AA* 表示本轮抓取失败、保留上次 AA 值；404 未发布档位不以其他模型补值。\n\n"
                f"飞书告警：{_feishu_configuration_status()}\n"
                "重置源：codexreset.org；源检查超过2小时或解析失败不触发告警。\n"
                "由 Hermes 发送到已配置的 Feishu 主页；"
                "24h 或 48h 重置概率超过 90% 时通知（24 小时最多一条）。"
            ),
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI", 9),
            justify="left",
            anchor="w",
            wraplength=320,
        ).pack(fill="x", padx=14, pady=(12, 0))
        tk.Button(
            window,
            text="关闭",
            command=window.destroy,
            bg=COLORS["border"],
            fg=COLORS["text"],
            activebackground=COLORS["panel_alt"],
            relief="flat",
            bd=0,
            padx=10,
        ).pack(anchor="e", padx=12, pady=(8, 12))
        window.protocol("WM_DELETE_WINDOW", window.destroy)
        window.update_idletasks()
        x = self.root.winfo_rootx() + self.root.winfo_width() - window.winfo_width()
        y = self.root.winfo_rooty() + self.root.winfo_height() + 4
        window.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _apply_size(self, preset: str, *, persist: bool = True) -> None:
        width, height, _label = SIZE_PRESETS[preset]
        scale = width / 232
        self._size_preset = preset
        for card in self.cards:
            card.set_size(width, height, scale)
        self._apply_layout(width, height)
        # Keep footer text in fixed pixels and scale it with the selected
        # preset.  The compact choices deliberately stay close to the cards'
        # fixed 13px title instead of shrinking to the old 9px tiny footer.
        footer_font_size = -{
            "tiny": 12,
            "small": 12,
            "standard": 13,
        }.get(preset, max(11, min(13, round(13 * scale))))
        self.status_label.configure(font=("Segoe UI", footer_font_size))
        reset_font_size = -max(13, min(14, abs(footer_font_size) + 1))
        self.reset_label.configure(font=("Segoe UI Semibold", reset_font_size))
        self.next_label.configure(font=("Segoe UI Semibold", footer_font_size))
        self.settings_button.configure(font=("Segoe UI Symbol", footer_font_size))
        self.hotkey_label.configure(font=("Segoe UI", footer_font_size))
        self._apply_footer_layout(footer_font_size)
        if hasattr(self, "reset_var"):
            self._render_reset_forecast()
        self.root.update_idletasks()
        self._place_near_codex(self._codex_rect)
        if persist and getattr(self, "_settings_persistence_ready", False):
            self._save_persisted_state()

    def _apply_layout_orientation(self, orientation: str) -> None:
        if orientation not in {"horizontal", "vertical"}:
            return
        self._layout_orientation = orientation
        self._apply_size(self._size_preset, persist=False)
        if getattr(self, "_settings_persistence_ready", False):
            self._save_persisted_state()

    def _apply_layout(self, width: int, height: int) -> None:
        """Rebuild the card grid for the selected orientation and preset."""
        visible_cards = [card for card in self.cards if f"{card.model}/{card.effort}" in self._selected_models]
        card_count = len(visible_cards)
        for card in self.cards:
            card.grid_remove()
        card_spacing = 2 * 2  # each card keeps padx=2 and pady=2

        # Clear both axes before configuring the active one.  Tk retains row
        # and column minsize values after a widget moves, so leaving the old
        # axis configured would make a vertical layout keep horizontal width
        # (or vice versa) in the requested geometry.
        for index in range(len(self.cards)):
            self.cards_frame.grid_rowconfigure(index, minsize=0, weight=0)
            self.cards_frame.grid_columnconfigure(index, minsize=0, weight=0)

        if self._layout_orientation == "vertical":
            # Wrap long vertical lists into another column before the footer
            # goes offscreen; selection never makes settings unreachable.
            rows = min(card_count, max(1, (self.root.winfo_screenheight() - 100) // (height + card_spacing)))
            columns = math.ceil(card_count / rows)
            frame_width = columns * (width + card_spacing)
            frame_height = rows * height + max(0, rows - 1) * card_spacing
            self.cards_frame.configure(width=frame_width, height=frame_height)
            self.cards_frame.grid_columnconfigure(0, minsize=width, weight=0)
            for index, card in enumerate(visible_cards):
                row, column = index % rows, index // rows
                self.cards_frame.grid_rowconfigure(row, minsize=height, weight=1)
                self.cards_frame.grid_columnconfigure(column, minsize=width, weight=0)
                card.grid(row=row, column=column)
        else:
            frame_width = card_count * width + max(0, card_count - 1) * card_spacing
            frame_height = height + card_spacing
            self.cards_frame.configure(width=frame_width, height=frame_height)
            self.cards_frame.grid_rowconfigure(0, minsize=height, weight=0)
            for index, card in enumerate(visible_cards):
                self.cards_frame.grid_columnconfigure(index, minsize=width, weight=1)
                card.grid(row=0, column=index)

    def _open_model_selection(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("选择显示的模型")
        window.configure(bg=COLORS["panel"])
        window.transient(self.root)
        window.resizable(True, True)
        window.grid_columnconfigure(0, weight=1)
        window.grid_rowconfigure(0, weight=1)
        # The choice list may grow or use high-DPI checkbox indicators.
        # Keep save controls outside its scrollable viewport.
        list_frame = tk.Frame(window, bg=COLORS["panel"])
        list_frame.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 0))
        list_frame.grid_columnconfigure(0, weight=1)
        list_frame.grid_rowconfigure(0, weight=1)
        canvas = tk.Canvas(list_frame, bg=COLORS["panel"], highlightthickness=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar = tk.Scrollbar(list_frame, orient="vertical", command=canvas.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=scrollbar.set)
        options = tk.Frame(canvas, bg=COLORS["panel"])
        option_item = canvas.create_window((0, 0), window=options, anchor="nw")
        options.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(option_item, width=max(event.width, options.winfo_reqwidth())))
        def scroll_choices(event):
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
            return "break"
        canvas.bind("<MouseWheel>", scroll_choices)
        choices = {}
        for index, (model, effort, label, _tone) in enumerate(MODEL_SPECS):
            key = f"{model}/{effort}"
            value = tk.BooleanVar(value=key in self._selected_models)
            choices[key] = value
            checkbox = tk.Checkbutton(options, text=label, variable=value, bg=COLORS["panel"],
                           fg=COLORS["text"], selectcolor=COLORS["panel_alt"],
                           font=("Segoe UI", -14))
            checkbox.grid(row=index // 2, column=index % 2, sticky="w", padx=12, pady=4)
            checkbox.bind("<MouseWheel>", scroll_choices)
        controls = tk.Frame(window, bg=COLORS["panel"])
        controls.grid(row=1, column=0, sticky="ew", padx=10, pady=8)
        controls.grid_columnconfigure(0, weight=1)
        note = tk.StringVar(value="至少选择一个；应用后自动保存，仍按智力降序排列。")
        tk.Label(controls, textvariable=note, bg=COLORS["panel"], fg=COLORS["muted"],
                 font=("Segoe UI", -12), wraplength=500).grid(row=0, column=0, sticky="w", pady=(0, 8))
        def apply():
            selected = {key for key, value in choices.items() if value.get()}
            if not selected:
                note.set("请至少保留一个模型。")
                return
            self._selected_models = selected
            self._apply_size(self._size_preset)
            window.destroy()
        tk.Button(controls, text="应用并保存", command=apply,
                  font=("Segoe UI Semibold", -14), padx=18, pady=6).grid(row=1, column=0, sticky="e")
        window.update_idletasks()
        width = max(560, options.winfo_reqwidth() + 52)
        height = min(760, max(480, options.winfo_reqheight() + controls.winfo_reqheight() + 48))
        window.minsize(min(width, 520), 260)
        window.geometry(f"{width}x{height}")

    def _apply_footer_layout(self, footer_font_size: int) -> None:
        """Lay out footer controls without allowing narrow vertical cards to overlap."""
        widgets = (
            self.status_label,
            self.reset_label,
            self.next_label,
            self.settings_button,
            self.hotkey_label,
        )
        # Widgets start out packed during construction.  Clear either manager
        # before rebuilding the orientation-specific grid so repeated toggles
        # cannot leave stale geometry behind.
        for widget in widgets:
            widget.pack_forget()
            widget.grid_forget()
        for index in range(5):
            self.footer.grid_columnconfigure(index, minsize=0, weight=0)
        for index in range(3):
            self.footer.grid_rowconfigure(index, minsize=0, weight=0)

        if self._layout_orientation == "vertical":
            # A compact first row keeps the complete status/timestamp visible;
            # the second row reserves independent space for the two actions.
            # A two-row footer can use a little more height than the
            # horizontal strip while still remaining substantially tighter
            # than the old 40px / 7px layout.  Cap at 12px so standard
            # vertical cards remain compact after increasing the horizontal
            # footer to 13px.
            vertical_font_size = -max(11, min(12, abs(footer_font_size) - 1))
            self.status_label.configure(font=("Segoe UI", vertical_font_size))
            vertical_reset_font_size = -max(12, min(13, abs(vertical_font_size) + 1))
            self.reset_label.configure(font=("Segoe UI Semibold", vertical_reset_font_size))
            self.next_label.configure(font=("Segoe UI Semibold", vertical_font_size))
            self.settings_button.configure(font=("Segoe UI Symbol", vertical_font_size))
            self.hotkey_label.configure(font=("Segoe UI", vertical_font_size))
            # Reserve just enough row height for the selected pixel font and
            # button glyph.  Explicit row sizes prevent clipping while
            # eliminating the old 18px/22px vertical blank space.
            row0_height = 17 if abs(vertical_font_size) == 11 else 18
            row1_height = 19 if abs(vertical_font_size) == 11 else 20
            self.footer.configure(height=row0_height + row1_height)
            self.footer.grid_columnconfigure(0, weight=1)
            self.footer.grid_columnconfigure(1, weight=0)
            self.footer.grid_columnconfigure(2, weight=0)
            self.footer.grid_rowconfigure(0, minsize=row0_height, weight=0)
            self.footer.grid_rowconfigure(1, minsize=row1_height, weight=0)
            self.status_label.grid(
                row=0,
                column=0,
                columnspan=3,
                sticky="ew",
                padx=(6, 6),
                pady=0,
            )
            self.reset_label.grid(
                row=1,
                column=0,
                sticky="w",
                padx=(6, 4),
                pady=0,
            )
            self.settings_button.grid(
                row=1,
                column=1,
                sticky="e",
                padx=(0, 4),
                pady=0,
            )
            self.next_label.grid(
                row=1,
                column=2,
                sticky="e",
                padx=(0, 6),
                pady=0,
            )
            # Keep the global hotkey functional while omitting its long hint
            # from the narrow vertical footer.
            self.hotkey_label.grid_forget()
            return

        self.footer.configure(height=22)
        self.footer.grid_columnconfigure(0, weight=1)
        self.footer.grid_rowconfigure(0, minsize=22, weight=0)
        self.status_label.grid(row=0, column=0, sticky="w", padx=(10, 0), pady=0)
        self.reset_label.grid(row=0, column=1, sticky="w", padx=(12, 0), pady=0)
        self.hotkey_label.grid(row=0, column=2, sticky="e", padx=(0, 14), pady=0)
        self.settings_button.grid(row=0, column=3, sticky="e", padx=(0, 8), pady=0)
        self.next_label.grid(row=0, column=4, sticky="e", padx=(0, 10), pady=0)

    def _context_menu(self, event: tk.Event) -> None:
        menu = tk.Menu(self.root, tearoff=False, bg=COLORS["panel"], fg=COLORS["text"], activebackground=COLORS["border"], activeforeground=COLORS["text"])
        menu.add_command(label="GPT-6.1 Sol 官方信息", command=lambda: messagebox.showinfo("GPT-6.1 Sol", SOL61_INFO, parent=self.root))
        menu.add_command(label="立即刷新", command=self.refresh_now)
        menu.add_command(label="隐藏监控", command=self.user_hide)
        menu.add_separator()
        menu.add_command(label="退出监控", command=self.close)
        menu.tk_popup(event.x_root, event.y_root)

    def _drag_begin(self, event: tk.Event) -> str:
        self.root.update_idletasks()
        self._dragging = True
        self._drag_start = (
            int(event.x_root),
            int(event.y_root),
            int(self.root.winfo_x()),
            int(self.root.winfo_y()),
        )
        return "break"

    def _drag_motion(self, event: tk.Event) -> str:
        if self._drag_start is None:
            return "break"
        start_x, start_y, window_x, window_y = self._drag_start
        x = window_x + int(event.x_root) - start_x
        y = window_y + int(event.y_root) - start_y
        x, y = self._clamp_position(x, y)
        self.root.geometry(f"+{x}+{y}")
        return "break"

    def _drag_end(self, event: tk.Event) -> str:
        if self._drag_start is None:
            return "break"
        start_x, start_y, window_x, window_y = self._drag_start
        x = window_x + int(event.x_root) - start_x
        y = window_y + int(event.y_root) - start_y
        x, y = self._clamp_position(x, y)
        self.root.geometry(f"+{x}+{y}")
        if self._codex_rect:
            left, top, _right, _bottom = self._codex_rect
            self._manual_offset = self._valid_offset((x - left, y - top))
        self._drag_start = None
        self._dragging = False
        if getattr(self, "_settings_persistence_ready", False):
            self._save_persisted_state()
        return "break"

    def _clamp_position(self, x: int, y: int) -> tuple[int, int]:
        self.root.update_idletasks()
        # Clamp against the complete virtual desktop, not only the primary
        # monitor.  The latter made the overlay stop at x=0..primary_width
        # while Codex continued moving onto a second monitor.
        SM_XVIRTUALSCREEN = 76
        SM_YVIRTUALSCREEN = 77
        SM_CXVIRTUALSCREEN = 78
        SM_CYVIRTUALSCREEN = 79
        screen_left = int(Win32.user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        screen_top = int(Win32.user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        screen_w = int(Win32.user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        screen_h = int(Win32.user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        screen_right = screen_left + screen_w
        screen_bottom = screen_top + screen_h
        width = max(self.root.winfo_reqwidth(), self.root.winfo_width())
        height = max(self.root.winfo_reqheight(), self.root.winfo_height())
        return (
            max(screen_left, min(int(x), screen_right - width - 8)),
            max(screen_top, min(int(y), screen_bottom - height - 8)),
        )

    def _place_near_codex(self, rect: tuple[int, int, int, int] | None) -> None:
        if self._dragging:
            return
        width = self.root.winfo_reqwidth()
        height = self.root.winfo_reqheight()
        if rect:
            left, top, right, bottom = rect
            if self._manual_offset is not None:
                offset_x, offset_y = self._manual_offset
                x, y = left + offset_x, top + offset_y
            else:
                # Default position: the top-center area. A subsequent drag
                # stores a relative offset and keeps following Codex.
                x = left + ((right - left) - width) // 2
                y = top + 18
        else:
            x, y = 40, 100
        x, y = self._clamp_position(x, y)
        self.root.geometry(f"+{x}+{y}")

    def _set_visible(self, visible: bool, rect: tuple[int, int, int, int] | None = None) -> None:
        # The model menu uses keyboard focus for reasoning-level changes.
        # Never raise the overlay over that menu while a switch is in flight.
        if self._switch_lock.locked():
            self._hide_overlay()
            return
        if visible and not self._user_hidden:
            self._place_near_codex(rect)
            self.root.deiconify()
            self.root.lift()
            # Tk's normal z-order is below the Electron renderer child windows
            # even while Codex is the foreground app.  Apply the temporary
            # topmost flag *after* lift: Tk's lift can otherwise restore the
            # normal band on some Windows builds.  The flag is immediately
            # undone in the hidden/background branch below, so a different
            # foreground application is never covered by the panel.
            Win32.topmost(self._hwnd, True)
        else:
            # Leaving the topmost band before withdrawing is important: a
            # hidden topmost window can otherwise reappear above an unrelated
            # application when Tk processes a later expose event.
            self._hide_overlay()

    def _codex_context_is_foreground(self, codex_hwnd: int) -> bool:
        """Return True only while input belongs to Codex or this monitor."""
        foreground = Win32.foreground()
        if not foreground:
            # Windows can briefly return NULL during an app switch.  Do not
            # raise anything in that gap; the next 160ms poll resolves it.
            return False
        foreground_root = Win32.root_owner(foreground)
        if foreground in {codex_hwnd, self._hwnd} or foreground_root in {codex_hwnd, self._hwnd}:
            return True
        foreground_pid = Win32.pid_for_window(foreground)
        if foreground_pid == os.getpid():
            # Includes the settings Toplevel without changing Codex z-order.
            return True
        codex_pid = Win32.pid_for_window(codex_hwnd)
        if foreground_pid == codex_pid:
            return True
        # Electron menus can use a helper process/window.  Recognize them by
        # the same executable-path/name rules as the main Codex frame.
        foreground_path = Win32.process_path(foreground_pid)
        return _looks_like_codex(
            foreground_path,
            Win32.window_text(foreground),
            Win32.class_name(foreground),
            os.path.basename(foreground_path),
        )

    def user_hide(self) -> None:
        self._user_hidden = True
        self._hide_overlay()

    def _hide_overlay(self) -> None:
        """Hide and remove the temporary topmost flag as one operation."""
        Win32.topmost(self._hwnd, False)
        self.root.withdraw()

    def _toggle_hotkey(self) -> None:
        self._user_hidden = not self._user_hidden
        if self._user_hidden:
            self._hide_overlay()
        else:
            self._set_visible(True, self._codex_rect)

    def _start_hotkey_thread(self) -> None:
        def watch() -> None:
            was_down = False
            while not self._hotkey_thread_stop.wait(0.05):
                down = Win32.key_down(0x11) and Win32.key_down(0x12) and Win32.key_down(0x4D)
                if down and not was_down and not self._closed:
                    self.root.after(0, self._toggle_hotkey)
                was_down = down

        self._hotkey_thread = threading.Thread(target=watch, name="codex-monitor-hotkey", daemon=True)
        self._hotkey_thread.start()

    def _poll_hotkey(self) -> None:
        if self._closed:
            return
        msg = wintypes.MSG()
        PM_REMOVE = 0x0001
        WM_HOTKEY = 0x0312
        # A NULL hWnd reads thread messages generated by RegisterHotKey(NULL,…)
        # while filtering only WM_HOTKEY, so Tk's normal event queue is left
        # untouched.
        while Win32.user32.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
            if int(msg.wParam) == self.HOTKEY_ID:
                self._toggle_hotkey()
        self.root.after(HOTKEY_POLL_MS, self._poll_hotkey)

    def switch_codex(self, model: str, effort: str, fast: bool = False) -> None:
        """Request a model/effort and optional speed change from a card."""
        if model not in {"gpt-6.1-sol", "gpt-6-luna", "gpt-6-astra"}:
            return
        if not self._switch_lock.acquire(blocking=False):
            self.status_var.set("正在切换，请稍候…")
            return
        display = f"{ {'gpt-6-luna': 'GPT-6 Luna', 'gpt-6-astra': 'GPT-6 Astra'}.get(model, 'GPT-6.1 Sol')} {effort}"
        mode = "快速" if fast else "标准"
        self.status_var.set(f"正在切换到 {display}…")
        self.header_status_var.set(f"切换模型/速度中 · {mode}")
        self._hide_overlay()
        threading.Thread(
            target=self._switch_worker,
            args=(model, effort, fast),
            daemon=True,
        ).start()

    def switch_speed(self, model: str, effort: str, fast: bool) -> None:
        """Switch speed when the selected card maps to a Codex UIA tier."""
        if model not in {"gpt-6.1-sol", "gpt-6-luna", "gpt-6-astra"}:
            self.status_var.set("该模型暂无 Codex 自动切换")
            self.header_status_var.set("仅显示公开监控数据")
            return
        self.switch_codex(model, effort, fast)

    def _switch_worker(self, model: str, effort: str, fast: bool) -> None:
        error: str | None = None
        try:
            hwnd, minimized, rect, _title = choose_codex_window()
            if hwnd is None or minimized or rect is None:
                raise RuntimeError("Codex 当前不可用")
            Win32.activate(hwnd)
            time.sleep(0.25)
            uia = CodexUIA(hwnd)
            actual_effort, _speed = uia.switch_model(model, effort)
            if actual_effort not in {"低", "中", "高", "极高", "最高", "超高"}:
                raise RuntimeError(f"Codex 未返回有效推理档位：{actual_effort}")
            uia.switch_speed(fast)
        except Exception as exc:  # UI automation must never kill polling
            error = str(exc).strip() or exc.__class__.__name__
        finally:
            if not self._closed:
                self.root.after(0, self._finish_switch, model, effort, fast, error)

    def _restore_data_status(self) -> None:
        self._status_restore_job = None
        self.status_var.set(self._data_status_text)

    def _finish_switch(self, model: str, effort: str, fast: bool, error: str | None) -> None:
        self._switch_lock.release()
        if self._status_restore_job is not None:
            self.root.after_cancel(self._status_restore_job)
            self._status_restore_job = None
        if error:
            self.status_var.set(f"切换失败：{error}")
            self.header_status_var.set("数据监控中")
        else:
            display = f"{ {'gpt-6-luna': 'GPT-6 Luna', 'gpt-6-astra': 'GPT-6 Astra'}.get(model, 'GPT-6.1 Sol')} {effort}"
            mode = "快速" if fast else "标准"
            self.status_var.set(f"已切换到 {display} · {mode}")
            self.header_status_var.set("Codex 运行中 · 每 10 分钟刷新")
        # Keep the result visible briefly, then restore the source update and
        # local fetch timestamps so switching never erases data freshness.
        self._status_restore_job = self.root.after(3500, self._restore_data_status)

    def _poll_codex(self) -> None:
        if self._closed:
            return
        # During normal operation the main window handle is stable.  Read its
        # rectangle directly at a smooth cadence; only rescan processes when
        # that handle disappears or loses its title/geometry.
        cached = self._codex_hwnd
        if cached is not None and Win32.user32.IsWindow(cached):
            cached_rect = Win32.rect(cached)
            cached_title = Win32.window_text(cached)
            if cached_rect and cached_title:
                hwnd = cached
                minimized = Win32.minimized(cached) or not Win32.visible(cached)
                rect = cached_rect
                title = cached_title
            else:
                hwnd, minimized, rect, title = choose_codex_window()
        else:
            hwnd, minimized, rect, title = choose_codex_window()
        # Process-path/title inspection can briefly fail while Electron is
        # repainting or changing renderer windows.  Keep a still-valid cached
        # top-level handle for a few polls so a transient miss cannot hide the
        # overlay or replace its data timestamp with "未运行".
        if hwnd is None and self._codex_hwnd is not None:
            cached = self._codex_hwnd
            cached_rect = Win32.rect(cached)
            if Win32.user32.IsWindow(cached) and cached_rect:
                hwnd = cached
                # IsIconic is the authoritative minimized state.  Electron
                # also clears IsWindowVisible for the main frame while it is
                # minimized, so treat that as minimized when the cached
                # handle is still alive.
                minimized = Win32.minimized(cached) or not Win32.visible(cached)
                rect = cached_rect
                title = Win32.window_text(cached)
                self._codex_miss_streak += 1
            else:
                self._codex_miss_streak += 1
        else:
            self._codex_miss_streak = 0
        self._codex_hwnd = hwnd or self._codex_hwnd
        self._codex_rect = rect or self._codex_rect
        if hwnd is None:
            state = "missing"
            self.header_status_var.set("等待 Codex 启动")
            if self._codex_state == "missing" or self._codex_miss_streak >= 5:
                self._hide_overlay()
        elif minimized:
            state = "minimized"
            self.header_status_var.set("Codex 已最小化")
            self._hide_overlay()
        elif not self._codex_context_is_foreground(hwnd):
            state = "background"
            self.header_status_var.set("Codex 位于后台")
            self._hide_overlay()
        else:
            state = "normal"
            self.header_status_var.set("Codex 运行中 · 每 10 分钟刷新")
            self._set_visible(True, rect)
        self._codex_state = state
        self.root.after(WINDOW_POLL_MS, self._poll_codex)

    def _schedule_fetch(self) -> None:
        if self._closed:
            return
        self.refresh_now()
        self._next_fetch_deadline = time.monotonic() + self.refresh_ms / 1000
        self.root.after(self.refresh_ms, self._schedule_fetch)

    def refresh_now(self) -> None:
        if self._fetching:
            return
        self._fetching = True
        self._data_status_text = "正在刷新AA数据…"
        self.status_var.set(self._data_status_text)
        threading.Thread(target=self._fetch_worker, daemon=True).start()

    def _fetch_worker(self) -> None:
        result = fetch_aa_metrics()
        aa_costs = {key: metric.cost for key, metric in result.metrics.items() if metric.cost is not None}
        try:
            reset_forecast = fetch_reset_observatory()
            reset_error = None
        except Exception as exc:
            # Reset Observatory is supplementary.  Keep the last successful
            # forecast in the UI when its public feed is temporarily down.
            reset_forecast = None
            reset_error = _format_error(exc)
        self._queue.put(
            replace(
                result,
                fast_metrics={},
                reset_forecast=reset_forecast,
                reset_error=reset_error,
                aa_costs=aa_costs,
            )
        )

    def _consume_fetch_results(self) -> None:
        if self._closed:
            return
        try:
            while True:
                result = self._queue.get_nowait()
                self._last_result = result
                self._last_fetch_monotonic = time.monotonic()
                self._fetching = False
                self._render_result(result)
        except queue.Empty:
            pass

        remaining = max(0, self._next_fetch_deadline - time.monotonic())
        minutes, seconds = divmod(int(remaining), 60)
        self.next_var.set(f"下次 {minutes:02d}:{seconds:02d}")
        self.root.after(250, self._consume_fetch_results)

    @staticmethod
    def _fast_family(model: str) -> str | None:
        if model == "gpt-6.1-sol":
            # The existing Sol speed records explicitly identify GPT-6 Sol.
            return None
        if model == "gpt-6-luna":
            return "luna"
        return None

    @classmethod
    def _make_fast_metric(
        cls,
        standard: Metric | None,
        radar: dict[str, FastRadarMetric],
    ) -> Metric | None:
        """Build an explicitly estimated Fast metric from published data."""
        if standard is not None and standard.source == "aa":
            # AA pages measure Standard API only; never reuse Radar ratios.
            return None
        if not metric_has_sufficient_samples(standard):
            return None
        family = cls._fast_family(standard.model)
        acceleration = radar.get(family).acceleration if family and family in radar else None
        # User-selected Luna fallback: 1.5x, explicitly an estimate.
        # Keep a valid published ratio when available; never invent timing
        # when the standard duration itself is missing.
        if standard.model == "gpt-6-luna" and (
            acceleration is None or not math.isfinite(acceleration) or acceleration <= 0
        ):
            acceleration = 1.5
        # User supplied current Astra client tooltip: '2x speed'. This is
        # an explicitly estimated duration, not a measured end-to-end result.
        if standard.model == "gpt-6-astra":
            acceleration = 2.0
        cost = standard.cost * fast_cost_multiplier(standard.model) if standard.cost is not None else None
        minutes = standard.minutes / acceleration if standard.minutes is not None and acceleration and acceleration > 0 else None
        return Metric(
            model=standard.model,
            effort=standard.effort,
            label=standard.label,
            tone=standard.tone,
            iq=standard.iq,
            cost=cost,
            minutes=minutes,
            samples=standard.samples,
            observed_at=radar.get(family).observed_at if family and family in radar else standard.observed_at,
            stale=standard.stale,
            estimated=True,
        )

    @staticmethod
    def _format_reset_probability(value: float | None) -> str:
        if value is None:
            return "—"
        return f"{round(value * 100):d}%"

    def _maybe_notify_reset_forecast(self, forecast: ResetForecast) -> None:
        """Schedule a non-blocking Feishu alert after the 24-hour cooldown."""
        if not _reset_alert_horizons(forecast):
            return
        if _hermes_executable() is None or self._closed:
            return
        with self._feishu_alert_lock:
            if self._feishu_alert_pending:
                return
            last_sent = self._last_reset_alert_sent_at
            if last_sent is not None and time.time() < last_sent + RESET_ALERT_COOLDOWN_SECONDS:
                return
            self._feishu_alert_pending = True
        threading.Thread(
            target=self._feishu_alert_worker,
            args=(forecast,),
            name="codex-monitor-feishu-alert",
            daemon=True,
        ).start()

    def _feishu_alert_worker(self, forecast: ResetForecast) -> None:
        error: str | None = None
        try:
            send_feishu_reset_alert(forecast)
        except Exception as exc:  # notification failures must not stop polling
            error = _format_error(exc)

        def finish() -> None:
            with self._feishu_alert_lock:
                self._feishu_alert_pending = False
                if error is None:
                    self._last_reset_alert_sent_at = time.time()
                    # Persist the cooldown immediately so a watchdog restart
                    # cannot send the same alert again within 24 hours.
                    self._save_persisted_state()
            # Keep the failure visible without replacing the data footer; the
            # next fetch will retry when the same threshold is still active.
            if error:
                self.header_status_var.set(f"飞书通知失败：{error}")

        if self._closed:
            with self._feishu_alert_lock:
                self._feishu_alert_pending = False
            return
        try:
            self.root.after(0, finish)
        except tk.TclError:
            with self._feishu_alert_lock:
                self._feishu_alert_pending = False

    def _render_reset_forecast(self, error: str | None = None) -> None:
        """Render the cached Observatory probability without blanking on errors."""
        forecast = self._cached_reset_forecast
        if forecast is None:
            self.reset_var.set("重置数据 —" if error is None else "重置数据不可用")
            self.reset_label.configure(fg=COLORS["dim"])
            return

        p24 = self._format_reset_probability(forecast.probability24h)
        p48 = self._format_reset_probability(forecast.probability48h)
        if self._layout_orientation == "vertical":
            # Keep both horizons explicit while fitting beside the gear and
            # next-refresh controls in the narrow vertical footer.
            text = f"24h{p24} 48h{p48}"
        else:
            text = f"重置24h {p24} · 48h {p48}"
        if forecast.stale or error:
            text += "*"
        self.reset_var.set(text)
        self.reset_label.configure(fg=COLORS["dim"] if forecast.stale or error else COLORS["warn"])

    def _render_result(self, result: FetchResult) -> None:
        if result.fast_metrics:
            self._cached_fast_radar.update(result.fast_metrics)
        if result.reset_forecast is not None:
            self._cached_reset_forecast = result.reset_forecast
            # Recovery heartbeat now owns notifications: probability arms
            # monitoring; an observed quota increase triggers the message.
        self._render_reset_forecast(result.reset_error)
        iq_by_card: dict[ModelCard, float | None] = {}
        stale_cards = 0
        for card in self.cards:
            model, effort, tone = card.model, card.effort, card.tone
            failed = result.error is not None or (model, effort) in (result.metric_errors or {})
            raw = result.metrics.get((model, effort))
            if raw is not None and not result.error:
                self._cached_metrics[(model, effort)] = raw
            if failed and raw is None:
                raw = self._cached_metrics.get((model, effort))
            card._aa_cost = raw.cost if raw is not None and raw.source == "aa" else None
            if raw is not None and failed:
                stale_cards += 1
            metric = None
            if raw is not None:
                metric = Metric(
                    model=model,
                    effort=effort,
                    label=card.label,
                    tone=tone,
                    iq=raw.iq,
                    cost=raw.cost,
                    minutes=raw.minutes,
                    samples=raw.samples,
                    observed_at=raw.observed_at,
                    stale=failed,
                    source=raw.source,
                    estimated=raw.estimated,
                    fetched_at=raw.fetched_at,
                )
            card.set_metric(metric, fast=False)
            card.set_metric(self._make_fast_metric(metric, self._cached_fast_radar), fast=True)
            family = self._fast_family(model)
            card.set_fast_radar(self._cached_fast_radar.get(family) if family else None)
            iq_by_card[card] = metric.iq if is_iq_score_displayable(metric) else None

        # Reorder the actual card objects, so their model-switch callbacks
        # remain attached to the correct model. Rows whose third-party IQ is
        # hidden stay in their original slots and never affect the ranking.
        original_order = {
            (model, effort): index
            for index, (model, effort, _label, _tone) in enumerate(MODEL_SPECS)
        }
        self.cards = order_cards_by_visible_iq(self.cards, iq_by_card, original_order)
        width, height, _label = SIZE_PRESETS[self._size_preset]
        self._apply_layout(width, height)
        self.root.update_idletasks()
        self._place_near_codex(self._codex_rect)
        if result.error:
            self._data_status_text = f"更新失败：{result.error} · 保留当前可用值"
            self.status_var.set(self._data_status_text)
            self.header_status_var.set("AA数据异常 · 无Radar回退")
        else:
            self._data_status_text = "AA数据已更新"
            if stale_cards:
                self._data_status_text = f"AA数据 · {stale_cards}档旧值*"
            elif any("HTTP Error 404" not in error for error in (result.metric_errors or {}).values()):
                self._data_status_text = "AA部分抓取失败"
            self.status_var.set(self._data_status_text)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._hotkey_thread_stop.set()
        try:
            Win32.unregister_hotkey(self._hwnd, self.HOTKEY_ID)
        except Exception:
            pass
        self._save_persisted_state()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Artificial Analysis model monitor")
    parser.add_argument("--api-url", default=os.environ.get("CODEXRADAR_URL", DEFAULT_API_URL))
    parser.add_argument("--interval-ms", type=int, default=int(os.environ.get("CODEXRADAR_INTERVAL_MS", DEFAULT_REFRESH_MS)))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if os.name != "nt":
        raise SystemExit("此监控器目前只支持 Windows。")
    app = OverlayApp(args)
    app.run()


if __name__ == "__main__":
    main()

