"""Simple RTL Persian web dashboard for monitoring and managing the Telegram crawler."""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
from collections import deque
from collections.abc import Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from flask import Flask, Response, jsonify, request

from .models import ChannelStatus, normalize_username
from .storage import ensure_schema

_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>داشبورد خزنده کانال‌های تلگرام</title>
  <style>
    :root {
      --bg: #0f172a;
      --surface: #1e293b;
      --surface-2: #273449;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --primary: #38bdf8;
      --primary-hover: #0ea5e9;
      --green: #22c55e;
      --amber: #f59e0b;
      --indigo: #818cf8;
      --slate: #64748b;
      --red: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Tahoma, "Vazirmatn", "Segoe UI", system-ui, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .container {
      max-width: 1280px;
      margin: 0 auto;
      padding: 20px 16px 40px;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 18px;
    }
    h1 {
      margin: 0;
      font-size: 1.35rem;
      font-weight: 700;
    }
    .subtitle {
      color: var(--muted);
      font-size: 0.85rem;
    }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
    }
    button, .btn {
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 13px;
      font-size: 0.85rem;
      font-family: inherit;
      cursor: pointer;
      text-decoration: none;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: background 0.15s ease, border-color 0.15s ease;
    }
    button:hover, .btn:hover {
      background: #334155;
    }
    button.primary {
      background: var(--primary);
      color: #082f49;
      border-color: var(--primary);
      font-weight: 700;
    }
    button.primary:hover {
      background: var(--primary-hover);
    }
    button.warn {
      border-color: rgba(245, 158, 11, 0.5);
      color: #fcd34d;
    }
    button:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }
    .toggle-label {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 0.85rem;
      color: var(--muted);
      cursor: pointer;
    }
    .cards {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px;
      margin-bottom: 14px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
    }
    .card-label {
      font-size: 0.8rem;
      color: var(--muted);
      margin-bottom: 4px;
    }
    .card-value {
      font-size: 1.5rem;
      font-weight: 700;
      direction: ltr;
      text-align: right;
    }
    .c-completed { color: var(--green); }
    .c-pending { color: var(--amber); }
    .c-non_persian { color: var(--indigo); }
    .c-invalid { color: var(--slate); }
    .c-error { color: var(--red); }
    .c-verified { color: var(--primary); }
    .c-hubs { color: #34d399; }
    .status-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 10px;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 700;
      background: rgba(100, 116, 139, 0.2);
      border: 1px solid var(--border);
      color: var(--muted);
    }
    .status-pill.active {
      background: rgba(34, 197, 94, 0.15);
      border-color: rgba(34, 197, 94, 0.45);
      color: #86efac;
    }

    .progress-wrap {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      margin-bottom: 16px;
    }
    .progress-meta {
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
      font-size: 0.82rem;
      color: var(--muted);
      margin-bottom: 8px;
    }
    .progress-bar {
      width: 100%;
      height: 10px;
      background: #0f172a;
      border-radius: 999px;
      overflow: hidden;
      display: flex;
    }
    .seg-completed { background: var(--green); }
    .seg-non_persian { background: var(--indigo); }
    .seg-invalid { background: var(--slate); }
    .seg-error { background: var(--red); }

    .grid-2 {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 14px;
      margin-bottom: 16px;
    }
    @media (max-width: 900px) {
      .grid-2 { grid-template-columns: 1fr; }
    }
    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px;
      margin-bottom: 16px;
    }
    .panel h2 {
      margin: 0 0 10px;
      font-size: 1rem;
    }
    textarea, input[type="text"], select {
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      font-family: inherit;
      font-size: 0.86rem;
    }
    textarea {
      width: 100%;
      min-height: 76px;
      resize: vertical;
      direction: ltr;
      text-align: left;
    }
    .row-actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      margin-top: 10px;
    }
    .notice {
      font-size: 0.82rem;
      color: var(--muted);
    }
    .notice.ok { color: #86efac; }
    .notice.err { color: #fca5a5; }

    .filters {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;
    }
    .filters input[type="text"] {
      flex: 1 1 220px;
    }
    .table-wrap {
      overflow-x: auto;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.84rem;
    }
    th, td {
      padding: 10px 8px;
      border-bottom: 1px solid var(--border);
      text-align: right;
      vertical-align: top;
    }
    th {
      color: var(--muted);
      font-weight: 600;
      white-space: nowrap;
    }
    .channel-cell {
      display: flex;
      align-items: center;
      gap: 10px;
      min-width: 190px;
    }
    .avatar {
      width: 36px;
      height: 36px;
      border-radius: 50%;
      object-fit: cover;
      background: #0f172a;
      border: 1px solid var(--border);
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-weight: 700;
      color: var(--primary);
      font-size: 0.85rem;
    }
    .channel-title {
      font-weight: 700;
      display: flex;
      align-items: center;
      gap: 5px;
    }
    .verified-badge {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 16px;
      height: 16px;
      border-radius: 50%;
      background: var(--primary);
      color: #082f49;
      font-size: 0.68rem;
      font-weight: 900;
      flex-shrink: 0;
    }
    .username-link {
      color: var(--primary);
      text-decoration: none;
      direction: ltr;
      display: inline-block;
      font-size: 0.8rem;
    }
    .username-link:hover { text-decoration: underline; }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 0.75rem;
      font-weight: 700;
      white-space: nowrap;
    }
    .b-completed { background: rgba(34, 197, 94, 0.15); color: #86efac; }
    .b-pending { background: rgba(245, 158, 11, 0.15); color: #fcd34d; }
    .b-non_persian { background: rgba(129, 140, 248, 0.15); color: #c7d2fe; }
    .b-invalid { background: rgba(100, 116, 139, 0.25); color: #cbd5e1; }
    .b-error { background: rgba(239, 68, 68, 0.15); color: #fca5a5; }

    .about-text {
      max-width: 320px;
      color: #cbd5e1;
      font-size: 0.8rem;
      white-space: pre-line;
      word-break: break-word;
    }
    .ltr { direction: ltr; unicode-bidi: embed; }
    .pagination {
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 12px;
      font-size: 0.84rem;
      color: var(--muted);
    }
    .logs-box {
      background: #0b1120;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
      height: 200px;
      overflow-y: auto;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.77rem;
      line-height: 1.45;
      direction: ltr;
      text-align: left;
      white-space: pre-wrap;
      word-break: break-word;
      color: #cbd5e1;
    }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>داشبورد خزنده کانال‌های تلگرام</h1>
        <div class="subtitle">پایش زنده صف خزش، وضعیت کانال‌ها، افزودن Seed و خروجی JSONL</div>
      </div>
      <div class="toolbar">
        <span id="crawlerStatusBadge" class="status-pill">⚪ آماده</span>
        <label class="toggle-label">
          <input type="checkbox" id="autoRefresh" checked />
          به‌روزرسانی خودکار (۵ ثانیه)
        </label>
        <button id="refreshBtn" type="button">به‌روزرسانی</button>
        <button id="requeueBtn" class="warn" type="button">تلاش مجدد خطاها</button>
        <a id="exportLink" class="btn" href="/api/export/jsonl">دانلود خروجی JSONL</a>
      </div>
    </header>

    <section class="cards">
      <div class="card"><div class="card-label">کل کانال‌ها</div><div class="card-value" id="stat-total">0</div></div>
      <div class="card"><div class="card-label">فارسی (تکمیل‌شده)</div><div class="card-value c-completed" id="stat-completed">0</div></div>
      <div class="card"><div class="card-label">در صف انتظار</div><div class="card-value c-pending" id="stat-pending">0</div></div>
      <div class="card"><div class="card-label">غیرفارسی</div><div class="card-value c-non_persian" id="stat-non_persian">0</div></div>
      <div class="card"><div class="card-label">نامعتبر / خصوصی</div><div class="card-value c-invalid" id="stat-invalid">0</div></div>
      <div class="card"><div class="card-label">خطا</div><div class="card-value c-error" id="stat-error">0</div></div>
      <div class="card"><div class="card-label">دارای تیک تایید</div><div class="card-value c-verified" id="stat-verified">0</div></div>
      <div class="card"><div class="card-label">تعداد هاب‌ها</div><div class="card-value c-hubs" id="stat-hubs_count">0</div></div>
    </section>

    <section class="progress-wrap">
      <div class="progress-meta">
        <span id="progressText">پیشرفت خزش: ۰٪</span>
        <span id="crawlSpeed">سرعت: 0 کانال/دقیقه</span>
        <span id="lastCrawled">آخرین خزش: —</span>
      </div>
      <div class="progress-bar" aria-label="پیشرفت خزش">
        <div class="seg-completed" id="seg-completed" style="width:0%"></div>
        <div class="seg-non_persian" id="seg-non_persian" style="width:0%"></div>
        <div class="seg-invalid" id="seg-invalid" style="width:0%"></div>
        <div class="seg-error" id="seg-error" style="width:0%"></div>
      </div>
    </section>

    <section class="grid-2">
      <div class="panel" style="margin-bottom:0">
        <h2>افزودن کانال اولیه (Seed)</h2>
        <textarea id="seedsInput" placeholder="zoomit&#10;@digiato&#10;https://t.me/s/varzesh3"></textarea>
        <div class="row-actions">
          <button id="addSeedsBtn" class="primary" type="button">افزودن به صف</button>
          <span id="actionNotice" class="notice"></span>
        </div>
      </div>

      <div class="panel" style="margin-bottom:0">
        <h2>آخرین لاگ‌های خزنده</h2>
        <div id="logsBox" class="logs-box">در حال بارگذاری...</div>
      </div>
    </section>

    <section class="panel">
      <h2>فهرست کانال‌ها</h2>
      <div class="filters">
        <select id="statusFilter">
          <option value="all">همه وضعیت‌ها</option>
          <option value="completed">فارسی (completed)</option>
          <option value="non_persian">غیرفارسی (non_persian)</option>
          <option value="pending">در انتظار (pending)</option>
          <option value="invalid">نامعتبر (invalid)</option>
          <option value="error">خطا (error)</option>
        </select>
        <select id="sortFilter">
          <option value="recent">جدیدترین</option>
          <option value="subscribers">بیشترین عضو</option>
          <option value="hubs">بیشترین کشف (Hub)</option>
        </select>
        <input id="searchInput" type="text" placeholder="جستجو بر اساس یوزرنیم، عنوان یا توضیحات..." />
        <label class="toggle-label">
          <input type="checkbox" id="verifiedFilter" />
          فقط تاییدشده
        </label>
      </div>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>کانال</th>
              <th>وضعیت</th>
              <th>تعداد اعضا</th>
              <th>کشف‌شده</th>
              <th>توضیحات</th>
              <th>کشف‌شده از</th>
              <th>زمان خزش</th>
            </tr>
          </thead>
          <tbody id="channelsBody">
            <tr><td colspan="7" class="notice">در حال بارگذاری...</td></tr>
          </tbody>
        </table>
      </div>

      <div class="pagination">
        <div id="pageInfo">صفحه ۱ از ۱</div>
        <div class="toolbar">
          <button id="prevPage" type="button">قبلی</button>
          <button id="nextPage" type="button">بعدی</button>
        </div>
      </div>
    </section>
  </div>

  <script>
    const state = { page: 1, pages: 1, perPage: 25, timer: null };

    const statusLabels = {
      completed: "فارسی",
      pending: "در انتظار",
      non_persian: "غیرفارسی",
      invalid: "نامعتبر",
      error: "خطا"
    };

    function escapeHtml(text) {
      if (text === null || text === undefined) return "";
      return String(text)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function truncate(text, maxLen = 130) {
      if (!text) return "—";
      return text.length > maxLen ? text.slice(0, maxLen) + "…" : text;
    }

    function setNotice(msg, kind = "") {
      const el = document.getElementById("actionNotice");
      el.textContent = msg;
      el.className = "notice " + kind;
    }

    async function loadStats() {
      const res = await fetch("/api/stats");
      const data = await res.json();
      for (const key of ["total", "completed", "pending", "non_persian", "invalid", "error", "verified", "hubs_count"]) {
        document.getElementById("stat-" + key).textContent = data[key] ?? 0;
      }
      const badge = document.getElementById("crawlerStatusBadge");
      if (data.crawler_active) {
        badge.textContent = "🟢 خزنده فعال";
        badge.className = "status-pill active";
      } else {
        badge.textContent = "⚪ آماده";
        badge.className = "status-pill";
      }
      const cpm = data.channels_per_min ?? 0;
      const cph = data.channels_per_hour ?? 0;
      document.getElementById("crawlSpeed").textContent = `سرعت: ${cpm} کانال/دقیقه (${cph}/ساعت)`;

      const total = data.total || 0;
      const done = total - (data.pending || 0);
      const pct = total > 0 ? Math.round((done / total) * 100) : 0;
      document.getElementById("progressText").textContent = `پیشرفت خزش: ${done} از ${total} (${pct}%)`;
      document.getElementById("lastCrawled").textContent = "آخرین خزش: " + (data.last_crawled_at || "—");

      for (const seg of ["completed", "non_persian", "invalid", "error"]) {
        const w = total > 0 ? ((data[seg] || 0) / total) * 100 : 0;
        document.getElementById("seg-" + seg).style.width = w.toFixed(2) + "%";
      }
    }

    async function loadChannels() {
      const status = document.getElementById("statusFilter").value;
      const sort = document.getElementById("sortFilter").value;
      const q = document.getElementById("searchInput").value.trim();
      const verified = document.getElementById("verifiedFilter").checked ? "1" : "";
      const params = new URLSearchParams({
        status,
        sort,
        q,
        page: String(state.page),
        per_page: String(state.perPage)
      });
      if (verified) params.set("verified", verified);

      const exportEl = document.getElementById("exportLink");
      exportEl.href = status !== "all" ? `/api/export/jsonl?status=${encodeURIComponent(status)}` : "/api/export/jsonl";

      const res = await fetch("/api/channels?" + params.toString());
      const data = await res.json();
      state.page = data.page;
      state.pages = data.pages;

      const tbody = document.getElementById("channelsBody");
      if (!data.items.length) {
        tbody.innerHTML = '<tr><td colspan="7" class="notice">موردی یافت نشد.</td></tr>';
      } else {
        tbody.innerHTML = data.items.map((item) => {
          const uname = escapeHtml(item.username);
          const title = escapeHtml(item.title || "@" + item.username);
          const initial = escapeHtml((item.username || "?").slice(0, 1).toUpperCase());
          const avatar = item.avatar_url
            ? `<img class="avatar" src="${escapeHtml(item.avatar_url)}" alt="${uname}" loading="lazy" />`
            : `<span class="avatar">${initial}</span>`;
          const verifiedBadge = item.is_verified ? '<span class="verified-badge" title="تاییدشده">✓</span>' : "";
          const badgeLabel = statusLabels[item.status] || escapeHtml(item.status);
          const subs = escapeHtml(item.subscribers_text || "—");
          const discoveredCount = escapeHtml(item.discovered_count ?? 0);
          const about = escapeHtml(truncate(item.about));
          const discovered = item.discovered_from ? `<span class="ltr">@${escapeHtml(item.discovered_from)}</span>` : "—";
          const crawled = escapeHtml(item.crawled_at || "—");
          return `
            <tr>
              <td>
                <div class="channel-cell">
                  ${avatar}
                  <div>
                    <div class="channel-title">${title} ${verifiedBadge}</div>
                    <a class="username-link" href="https://t.me/s/${uname}" target="_blank" rel="noopener noreferrer">@${uname}</a>
                  </div>
                </div>
              </td>
              <td><span class="badge b-${escapeHtml(item.status)}">${badgeLabel}</span></td>
              <td class="ltr">${subs}</td>
              <td class="ltr">${discoveredCount}</td>
              <td><div class="about-text">${about}</div></td>
              <td>${discovered}</td>
              <td class="ltr">${crawled}</td>
            </tr>`;
        }).join("");
      }

      document.getElementById("pageInfo").textContent =
        `صفحه ${data.page} از ${data.pages} (مجموع: ${data.total})`;
      document.getElementById("prevPage").disabled = data.page <= 1;
      document.getElementById("nextPage").disabled = data.page >= data.pages;
    }

    async function loadLogs() {
      const res = await fetch("/api/logs?lines=60");
      const data = await res.json();
      const box = document.getElementById("logsBox");
      if (!data.lines.length) {
        box.textContent = "لاگی ثبت نشده است.";
        return;
      }
      box.textContent = data.lines.join("\\n");
      box.scrollTop = box.scrollHeight;
    }

    async function refreshAll() {
      try {
        await Promise.all([loadStats(), loadChannels(), loadLogs()]);
      } catch (err) {
        setNotice("خطا در دریافت اطلاعات از سرور", "err");
      }
    }

    document.getElementById("refreshBtn").addEventListener("click", refreshAll);

    document.getElementById("addSeedsBtn").addEventListener("click", async () => {
      const text = document.getElementById("seedsInput").value.trim();
      if (!text) {
        setNotice("لطفاً حداقل یک نام کاربری وارد کنید.", "err");
        return;
      }
      const res = await fetch("/api/seeds", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text })
      });
      const data = await res.json();
      setNotice(`افزوده‌شده به صف: ${data.added} | معتبر: ${data.accepted.length} | نامعتبر: ${data.invalid.length}`, "ok");
      document.getElementById("seedsInput").value = "";
      state.page = 1;
      await refreshAll();
    });

    document.getElementById("requeueBtn").addEventListener("click", async () => {
      const res = await fetch("/api/requeue-errors", { method: "POST" });
      const data = await res.json();
      setNotice(`${data.requeued} کانال دارای خطا به صف انتظار بازگشت.`, "ok");
      await refreshAll();
    });

    document.getElementById("statusFilter").addEventListener("change", () => {
      state.page = 1;
      loadChannels();
    });
    document.getElementById("sortFilter").addEventListener("change", () => {
      state.page = 1;
      loadChannels();
    });
    document.getElementById("verifiedFilter").addEventListener("change", () => {
      state.page = 1;
      loadChannels();
    });

    let searchTimer = null;
    document.getElementById("searchInput").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.page = 1;
        loadChannels();
      }, 250);
    });

    document.getElementById("prevPage").addEventListener("click", () => {
      if (state.page > 1) {
        state.page -= 1;
        loadChannels();
      }
    });
    document.getElementById("nextPage").addEventListener("click", () => {
      if (state.page < state.pages) {
        state.page += 1;
        loadChannels();
      }
    });

    function syncAutoRefresh() {
      clearInterval(state.timer);
      if (document.getElementById("autoRefresh").checked) {
        state.timer = setInterval(refreshAll, 5000);
      }
    }
    document.getElementById("autoRefresh").addEventListener("change", syncAutoRefresh);

    refreshAll();
    syncAutoRefresh();
  </script>
</body>
</html>
"""


def _open_db(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and ensure the schema exists."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    ensure_schema(conn)
    conn.commit()
    return conn


@contextmanager
def _db_session(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Context manager that guarantees closing the SQLite connection after each request."""
    conn = _open_db(db_path)
    try:
        yield conn
    finally:
        conn.close()


def _parse_int_arg(raw: str | None, default: int, minimum: int, maximum: int) -> int:
    """Parse a bounded integer query parameter with safe fallback."""
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


_CHANNEL_COLUMNS = (
    "username, status, title, subscribers_text, subscribers_count, "
    "discovered_count, about, avatar_url, is_verified, discovered_from, crawled_at"
)

_SORT_ORDER_SQL: dict[str, str] = {
    "recent": "(crawled_at IS NULL) ASC, crawled_at DESC, rowid DESC",
    "subscribers": "COALESCE(subscribers_count, -1) DESC, rowid DESC",
    "hubs": "discovered_count DESC, COALESCE(subscribers_count, -1) DESC",
}


def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a SQLite row into a serializable channel dictionary."""
    username = row["username"]
    status = row["status"]
    return {
        "username": username,
        "status": status,
        "is_persian": status == ChannelStatus.COMPLETED.value,
        "title": row["title"],
        "subscribers_text": row["subscribers_text"],
        "subscribers_count": row["subscribers_count"],
        "discovered_count": int(row["discovered_count"] or 0),
        "about": row["about"],
        "avatar_url": row["avatar_url"],
        "is_verified": bool(row["is_verified"]),
        "discovered_from": row["discovered_from"],
        "crawled_at": row["crawled_at"],
        "url": f"https://t.me/s/{username}",
    }


def create_app(
    db_path: Path | str = "crawler.db",
    log_file: Path | str = "crawler.log",
) -> Flask:
    """Create and configure the Flask dashboard application."""
    db_file = Path(db_path)
    log_path = Path(log_file)
    app = Flask(__name__)
    app.config["JSON_AS_ASCII"] = False

    @app.get("/")
    def index() -> Response:
        return Response(_DASHBOARD_HTML, mimetype="text/html; charset=utf-8")

    @app.get("/api/stats")
    def api_stats() -> Response:
        stats: dict[str, Any] = {status.value: 0 for status in ChannelStatus}
        stats["total"] = 0
        stats["verified"] = 0
        stats["last_crawled_at"] = None
        stats["channels_per_min"] = 0.0
        stats["channels_per_hour"] = 0
        stats["hubs_count"] = 0
        stats["crawler_active"] = False

        now = datetime.now(timezone.utc)
        cutoff_10m = (now - timedelta(minutes=10)).isoformat()
        cutoff_90s = (now - timedelta(seconds=90)).isoformat()

        with _db_session(db_file) as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM channels GROUP BY status"
            ).fetchall()
            total = 0
            for row in rows:
                count = int(row["cnt"])
                stats[row["status"]] = count
                total += count
            stats["total"] = total

            extra = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN is_verified = 1 THEN 1 ELSE 0 END) AS verified_cnt,
                    MAX(crawled_at) AS last_crawled_at,
                    SUM(CASE WHEN crawled_at IS NOT NULL AND julianday(crawled_at) >= julianday(?) THEN 1 ELSE 0 END) AS recent_10m_cnt,
                    SUM(CASE WHEN crawled_at IS NOT NULL AND julianday(crawled_at) >= julianday(?) THEN 1 ELSE 0 END) AS recent_90s_cnt,
                    SUM(CASE WHEN status = 'completed' AND COALESCE(discovered_count, 0) >= 3 THEN 1 ELSE 0 END) AS hubs_cnt
                FROM channels
                """,
                (cutoff_10m, cutoff_90s),
            ).fetchone()
            if extra is not None:
                stats["verified"] = int(extra["verified_cnt"] or 0)
                stats["last_crawled_at"] = extra["last_crawled_at"]
                recent_10m = int(extra["recent_10m_cnt"] or 0)
                recent_90s = int(extra["recent_90s_cnt"] or 0)
                cpm = round(recent_10m / 10.0, 1)
                stats["channels_per_min"] = cpm
                stats["channels_per_hour"] = int(round(cpm * 60))
                stats["hubs_count"] = int(extra["hubs_cnt"] or 0)
                stats["crawler_active"] = recent_90s > 0

        return jsonify(stats)

    @app.get("/api/channels")
    def api_channels() -> Response:
        status = (request.args.get("status") or "all").strip().lower()
        sort = (request.args.get("sort") or "recent").strip().lower()
        query = (request.args.get("q") or "").strip()
        verified_raw = (request.args.get("verified") or "").strip().lower()
        page = _parse_int_arg(request.args.get("page"), default=1, minimum=1, maximum=100_000)
        per_page = _parse_int_arg(request.args.get("per_page"), default=25, minimum=1, maximum=100)
        order_sql = _SORT_ORDER_SQL.get(sort, _SORT_ORDER_SQL["recent"])

        where_clauses: list[str] = []
        params: list[Any] = []

        valid_statuses = {s.value for s in ChannelStatus}
        if status and status != "all" and status in valid_statuses:
            where_clauses.append("status = ?")
            params.append(status)

        if verified_raw in {"1", "true", "yes"}:
            where_clauses.append("is_verified = 1")

        if query:
            like = f"%{query}%"
            where_clauses.append(
                "(LOWER(username) LIKE LOWER(?) OR LOWER(COALESCE(title, '')) LIKE LOWER(?) "
                "OR LOWER(COALESCE(about, '')) LIKE LOWER(?))"
            )
            params.extend([like, like, like])

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with _db_session(db_file) as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM channels {where_sql}",
                params,
            ).fetchone()
            total = int(total_row["cnt"]) if total_row is not None else 0
            pages = max(1, math.ceil(total / per_page)) if total else 1
            page = min(page, pages)
            offset = (page - 1) * per_page

            rows = conn.execute(
                f"""
                SELECT {_CHANNEL_COLUMNS}
                FROM channels
                {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                [*params, per_page, offset],
            ).fetchall()

        return jsonify(
            {
                "items": [_row_to_item(row) for row in rows],
                "total": total,
                "page": page,
                "per_page": per_page,
                "pages": pages,
            }
        )

    @app.get("/api/hubs")
    def api_hubs() -> Response:
        limit = _parse_int_arg(request.args.get("limit"), default=20, minimum=1, maximum=100)
        with _db_session(db_file) as conn:
            rows = conn.execute(
                f"""
                SELECT {_CHANNEL_COLUMNS}
                FROM channels
                WHERE status = ? AND COALESCE(discovered_count, 0) > 0
                ORDER BY discovered_count DESC, COALESCE(subscribers_count, -1) DESC
                LIMIT ?
                """,
                (ChannelStatus.COMPLETED.value, limit),
            ).fetchall()
        return jsonify({"items": [_row_to_item(row) for row in rows]})

    @app.get("/api/logs")
    def api_logs() -> Response:
        limit = _parse_int_arg(request.args.get("lines"), default=50, minimum=1, maximum=300)
        if not log_path.exists():
            return jsonify({"lines": []})

        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            tail = deque((line.rstrip("\r\n") for line in fh), maxlen=limit)
        return jsonify({"lines": list(tail)})

    @app.post("/api/seeds")
    def api_seeds() -> Response:
        payload = request.get_json(silent=True) or {}
        raw_items: list[str] = []

        if isinstance(payload.get("seeds"), list):
            raw_items.extend(str(item) for item in payload["seeds"])
        if isinstance(payload.get("text"), str):
            raw_items.extend(re.split(r"[\s,;]+", payload["text"]))

        accepted: list[str] = []
        invalid: list[str] = []
        seen: set[str] = set()

        for token in raw_items:
            cleaned = token.strip()
            if not cleaned:
                continue
            normalized = normalize_username(cleaned, allow_s_prefix=True)
            if normalized is None:
                invalid.append(cleaned)
            elif normalized not in seen:
                seen.add(normalized)
                accepted.append(normalized)

        added = 0
        if accepted:
            rows = [(username, ChannelStatus.PENDING.value, None) for username in accepted]
            with _db_session(db_file) as conn:
                before = conn.total_changes
                with conn:
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO channels (username, status, discovered_from)
                        VALUES (?, ?, ?)
                        """,
                        rows,
                    )
                added = conn.total_changes - before

        return jsonify({"added": added, "accepted": accepted, "invalid": invalid})

    @app.post("/api/requeue-errors")
    def api_requeue_errors() -> Response:
        with _db_session(db_file) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE channels
                    SET status = ?, crawled_at = NULL
                    WHERE status = ?
                    """,
                    (ChannelStatus.PENDING.value, ChannelStatus.ERROR.value),
                )
            requeued = cursor.rowcount
        return jsonify({"requeued": requeued})

    @app.get("/api/export/jsonl")
    def api_export_jsonl() -> Response:
        status_arg = (request.args.get("status") or "").strip().lower()
        valid_statuses = {s.value for s in ChannelStatus}

        if status_arg and status_arg != "all" and status_arg in valid_statuses:
            statuses = (status_arg,)
        else:
            statuses = (ChannelStatus.COMPLETED.value, ChannelStatus.NON_PERSIAN.value)

        placeholders = ", ".join("?" for _ in statuses)
        with _db_session(db_file) as conn:
            rows = conn.execute(
                f"""
                SELECT {_CHANNEL_COLUMNS}
                FROM channels
                WHERE status IN ({placeholders})
                ORDER BY rowid ASC
                """,
                statuses,
            ).fetchall()

        lines = [
            json.dumps(_row_to_item(row), ensure_ascii=False)
            for row in rows
        ]
        body = ("\n".join(lines) + "\n") if lines else ""
        return Response(
            body,
            mimetype="application/x-ndjson; charset=utf-8",
            headers={
                "Content-Disposition": "attachment; filename=channels_export.jsonl",
            },
        )

    return app


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for the dashboard web server."""
    parser = argparse.ArgumentParser(
        description="Run the RTL Persian web dashboard for the Telegram channel crawler."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("crawler.db"),
        help="Path to the SQLite crawler database (default: crawler.db)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=Path("crawler.log"),
        help="Path to the crawler log file (default: crawler.log)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host address to bind the web server to (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to bind the web server to (default: 8080)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and launch the Flask dashboard server."""
    args = build_arg_parser().parse_args(argv)
    app = create_app(db_path=args.db, log_file=args.log_file)
    app.run(host=args.host, port=args.port, debug=False)
    return 0
