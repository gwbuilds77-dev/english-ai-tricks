#!/usr/bin/env python3
"""QC validator for tricks.json."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TRICKS_PATH = Path("tricks.json")

REQUIRED_STR_FIELDS = [
    "id",
    "slug",
    "title",
    "pain_point_hook",
    "prompt_template",
    "curator_note",
    "updated_at",
]

REQUIRED_LIST_FIELDS = ["scenes", "pitfalls"]
OPTIONAL_LIST_FIELDS = ["subjects", "badges"]

ID_PATTERN = re.compile(r"^TRK-\d{3,}$")
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 允許「嚴禁／禁止／不用 KK 音標」等提醒句，但攔截其他未否定的 KK 提及
NEGATED_KK = re.compile(
    r"(?:嚴禁|禁止|禁用|不用|不要|不建議|別用|不含|非|避免|排除|不得|不可|拒絕|不採|捨棄)"
    r"(?:使用|採用)?\s*K\.?K\.?\s*音標?",
    re.IGNORECASE,
)
KK_MENTION = re.compile(
    r"K\.?K\.?\s*音標|(?<![A-Za-z])K\.?K\.?(?![A-Za-z])\s*[:：/\[]",
    re.IGNORECASE,
)

PLACEHOLDER_PATTERNS = [
    (re.compile(r"\b(?:TODO|TBD|FIXME|INSERT_URL|LOREM IPSUM)\b", re.IGNORECASE), "疑似未清理的佔位符"),
    (re.compile(r"https?://(?:www\.)?example\.com\b", re.IGNORECASE), "疑似範例假網址 example.com"),
]

CLICHE_PHRASES = [
    "學習才真的發生",
    "擁抱 AI",
    "解鎖無限可能",
    "開啟全新篇章",
    "在這個瞬息萬變",
    "AI 時代必備",
    "顛覆你的想像",
    "賦能",
    "效率翻倍的秘密",
]

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def emit(level: str, msg: str) -> None:
    print(f"::{level}::{msg}")


def check_url(url: str, timeout: int = 10) -> tuple[str, str]:
    """Return ('ok'|'warn'|'error', detail)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "error", f"網址格式不合法：{url}"

    def attempt(method: str) -> tuple[int | None, str]:
        headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"}
        if method == "GET":
            headers["Range"] = "bytes=0-1024"
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, ""
        except urllib.error.HTTPError as e:
            return e.code, str(e.reason)
        except Exception as e:
            return None, str(e)

    status, reason = attempt("HEAD")
    if status in (400, 403, 405, 501) or status is None:
        status, reason = attempt("GET")

    if status is not None and 200 <= status < 400:
        return "ok", f"HTTP {status}"
    if status in (404, 410):
        return "error", f"死連結（HTTP {status}）：{url}"
    if status is not None:
        return "warn", f"HTTP {status}（可能是網站防爬蟲，建議手動點開確認）：{url}"
    return "warn", f"連線逾時或失敗（{reason}，建議手動點開確認）：{url}"


def collect_text_values(obj: object) -> str:
    if isinstance(obj, str):
        return obj + "\n"
    if isinstance(obj, list):
        return "".join(collect_text_values(x) for x in obj)
    if isinstance(obj, dict):
        return "".join(collect_text_values(v) for v in obj.values())
    return ""


def write_summary(errors: list[str], warnings: list[str], count: int) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    status_badge = "PASS" if not errors else "FAIL"
    lines = [
        f"## 招數庫品管報告（{status_badge}）",
        "",
        f"- 檢查卡片數：**{count}** 則",
        f"- 錯誤（紅燈擋下）：**{len(errors)}** 項",
        f"- 提醒（黃燈人工看一眼）：**{len(warnings)}** 項",
        "",
    ]
    if errors:
        lines.append("### 必須修正（Errors）")
        lines.extend(f"- {e}" for e in errors)
        lines.append("")
    if warnings:
        lines.append("### 建議人工複查（Warnings）")
        lines.extend(f"- {w}" for w in warnings)
        lines.append("")
    if not errors and not warnings:
        lines.append("全部自動檢查通過，可以安心看內容品味與語氣後再合併。")
    with open(summary_file, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    if not TRICKS_PATH.exists():
        errors.append("找不到 tricks.json 檔案。")
        write_summary(errors, warnings, 0)
        emit("error", errors[0])
        return 1

    try:
        data = json.loads(TRICKS_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        msg = f"tricks.json 不是合法 JSON（第 {e.lineno} 行、第 {e.colno} 欄）：{e.msg}"
        errors.append(msg)
        write_summary(errors, warnings, 0)
        emit("error", msg)
        return 1

    if not isinstance(data, list) or not data:
        msg = "tricks.json 最外層必須是非空陣列 [ ... ]。"
        errors.append(msg)
        write_summary(errors, warnings, 0)
        emit("error", msg)
        return 1

    seen_ids: set[str] = set()
    seen_slugs: set[str] = set()
    seen_urls: dict[str, str] = {}

    for idx, item in enumerate(data, start=1):
        label = item.get("id", f"第 {idx} 筆") if isinstance(item, dict) else f"第 {idx} 筆"
        if not isinstance(item, dict):
            errors.append(f"{label}：卡片必須是 JSON 物件。")
            continue

        # 必填字串欄位
        for field in REQUIRED_STR_FIELDS:
            val = item.get(field)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{label}：缺少必填文字欄位或內容為空 `{field}`。")

        # ID 與 slug 格式、重複檢查
        cid = item.get("id")
        if isinstance(cid, str):
            if not ID_PATTERN.match(cid):
                errors.append(f"{label}：`id` 格式應為 TRK-001 這種編號（目前為 `{cid}`）。")
            if cid in seen_ids:
                errors.append(f"{label}：`id` 重複了（`{cid}`）。")
            seen_ids.add(cid)

        slug = item.get("slug")
        if isinstance(slug, str) and slug.strip():
            if not SLUG_PATTERN.match(slug):
                warnings.append(f"{label}：`slug` 建議只用小寫英文、數字與連字號（目前為 `{slug}`）。")
            if slug in seen_slugs:
                errors.append(f"{label}：`slug` 重複了（`{slug}`）。")
            seen_slugs.add(slug)

        # 日期格式
        updated_at = item.get("updated_at")
        if isinstance(updated_at, str) and updated_at.strip():
            if not DATE_PATTERN.match(updated_at):
                errors.append(f"{label}：`updated_at` 必須是 YYYY-MM-DD（目前為 `{updated_at}`）。")
            else:
                try:
                    dt.date.fromisoformat(updated_at)
                except ValueError:
                    errors.append(f"{label}：`updated_at` 不是合法日期（`{updated_at}`）。")

        # 必填與選填陣列欄位
        for field in REQUIRED_LIST_FIELDS:
            val = item.get(field)
            if not isinstance(val, list) or not val or not all(isinstance(x, str) and x.strip() for x in val):
                errors.append(f"{label}：`{field}` 必須是非空的字串陣列。")
        for field in OPTIONAL_LIST_FIELDS:
            if field in item:
                val = item[field]
                if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                    errors.append(f"{label}：`{field}` 必須是字串陣列。")

        # dumb_vs_smart 結構
        dvs = item.get("dumb_vs_smart")
        if not isinstance(dvs, dict) or not str(dvs.get("dumb", "")).strip() or not str(dvs.get("smart", "")).strip():
            errors.append(f"{label}：`dumb_vs_smart` 必須包含非空的 `dumb` 與 `smart`。")

        # prompt_template 大括號配對檢查（避免網頁變數填空失效）
        tpl = item.get("prompt_template")
        if isinstance(tpl, str):
            if tpl.count("{{") != tpl.count("}}"):
                errors.append(f"{label}：`prompt_template` 的 `{{{{` 與 `}}}}` 數量不成對，會影響網頁填空功能。")

        # time_saved_minutes 與 feedback 型別檢查
        if "time_saved_minutes" in item:
            tsm = item["time_saved_minutes"]
            if isinstance(tsm, bool) or not isinstance(tsm, (int, float)) or tsm < 0:
                errors.append(f"{label}：`time_saved_minutes` 必須是非負數字。")

        if "feedback" in item:
            fb = item["feedback"]
            if (
                not isinstance(fb, dict)
                or isinstance(fb.get("helpful_count"), bool)
                or isinstance(fb.get("fail_count"), bool)
                or not isinstance(fb.get("helpful_count"), int)
                or not isinstance(fb.get("fail_count"), int)
            ):
                errors.append(f"{label}：`feedback` 需含整數 `helpful_count` 與 `fail_count`。")

        # source_url 檢查與死連結測試
        if "source_url" not in item:
            errors.append(f"{label}：缺少獨立 `source_url` 欄位（沒有外部網址請填 \"\"）。")
        else:
            surl = item["source_url"]
            if not isinstance(surl, str):
                errors.append(f"{label}：`source_url` 必須是字串。")
            elif surl.strip():
                surl_clean = surl.strip()
                if surl_clean in seen_urls:
                    warnings.append(f"{label}：`source_url` 與 `{seen_urls[surl_clean]}` 重複：{surl_clean}")
                else:
                    seen_urls[surl_clean] = label
                state, detail = check_url(surl_clean)
                if state == "error":
                    errors.append(f"{label}：{detail}")
                elif state == "warn":
                    warnings.append(f"{label}：{detail}")

        # 內文文字規則檢查（KK 音標、佔位符、雞湯禁語）
        full_text = collect_text_values(item)
        cleaned_for_kk = NEGATED_KK.sub("", full_text)
        if KK_MENTION.search(cleaned_for_kk):
            errors.append(f"{label}：偵測到疑似使用 KK 音標（請改用切音節拼字＋美式 IPA）。")

        for pat, desc in PLACEHOLDER_PATTERNS:
            if pat.search(full_text):
                errors.append(f"{label}：{desc}。")

        for phrase in CLICHE_PHRASES:
            if phrase in full_text:
                warnings.append(f"{label}：出現偏罐頭雞湯用語「{phrase}」，建議改得更講人話。")

    for w in warnings:
        emit("warning", w)
    for e in errors:
        emit("error", e)

    write_summary(errors, warnings, len(data))

    print(f"檢查完成：{len(data)} 則卡片，{len(errors)} 個錯誤，{len(warnings)} 個提醒。")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
