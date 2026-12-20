"""Responsive local Agent Ambo-style Web Dashboard for the Wellfound Auto-Apply Agent."""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from collections import deque
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from adapters.linkedin import LinkedInAdapter
from config import (
    BASE_DIR,
    CANDIDATE_PROFILE,
    DAILY_APPLICATION_CAP,
    ENV_PATH,
    EXPERIENCE_MODULES,
    LLMConfig,
    WELLFOUND_SEARCH_URLS,
    load_env_file,
)
from db import DatabaseManager
from pitch_generator import PitchGenerator
from wellfound_agent import DryRunDraft, WellfoundAgent


HTML_TEMPLATE = """<!doctype html>
<html lang="en" data-theme="emerald">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Jobris · Agentic Auto-Apply Command Center</title>
  <style>
    :root {
      --bg: #080c0b;
      --rail: #0b100f;
      --surface: #111615;
      --surface-2: #161d1b;
      --surface-3: #1c2522;
      --border: #222c29;
      --border-hi: #2e3d38;
      --text: #f3f7f5;
      --text-soft: #9ca8a3;
      --muted: #6e7b76;
      --accent: #00d27a;
      --accent-2: #10b981;
      --accent-glow: rgba(16, 185, 129, 0.22);
      --accent-soft: rgba(16, 185, 129, 0.12);
      --amber: #f5b942;
      --amber-glow: rgba(245, 185, 66, 0.16);
      --rose: #ff5d6c;
      --rose-glow: rgba(255, 93, 108, 0.18);
      --blue: #38bdf8;
    }
    html[data-theme="sapphire"] {
      --bg: #070b14;
      --rail: #0a101d;
      --surface: #0f172a;
      --surface-2: #152038;
      --surface-3: #1b2946;
      --border: #1e2d4a;
      --border-hi: #2d426b;
      --accent: #38bdf8;
      --accent-2: #0ea5e9;
      --accent-glow: rgba(56, 189, 248, 0.22);
      --accent-soft: rgba(56, 189, 248, 0.12);
    }
    html[data-theme="amethyst"] {
      --bg: #0b0812;
      --rail: #100b1b;
      --surface: #151022;
      --surface-2: #1c152e;
      --surface-3: #251c3d;
      --border: #2a2042;
      --border-hi: #3b2d5c;
      --accent: #c084fc;
      --accent-2: #a855f7;
      --accent-glow: rgba(192, 132, 252, 0.22);
      --accent-soft: rgba(192, 132, 252, 0.12);
    }

    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
      min-height: 100vh;
      display: flex;
    }
    a { color: var(--accent); text-decoration: none; }
    a:hover { text-decoration: underline; }

    /* Left Slim Icon Rail (matching reference) */
    .left-rail {
      width: 58px;
      background: var(--rail);
      border-right: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      align-items: center;
      padding: 16px 0;
      gap: 14px;
      position: fixed;
      top: 0; left: 0; bottom: 0;
      z-index: 60;
    }
    .rail-logo {
      width: 34px; height: 34px; border-radius: 10px;
      display: grid; place-items: center;
      color: var(--accent); font-weight: 900; font-size: 18px;
      background: var(--accent-soft); border: 1px solid var(--accent-glow);
      margin-bottom: 6px;
    }
    .rail-btn {
      width: 36px; height: 36px; border-radius: 10px;
      display: grid; place-items: center; cursor: pointer;
      border: 1px solid transparent; background: transparent;
      color: var(--text-soft); font-size: 16px; transition: all .15s ease;
    }
    .rail-btn:hover { background: var(--surface-2); color: var(--text); border-color: var(--border); }
    .rail-btn.primary {
      background: var(--accent); color: #041c12; font-weight: 800;
      box-shadow: 0 0 18px var(--accent-glow);
    }
    .rail-btn.active {
      background: var(--accent-soft); color: var(--accent); border-color: var(--accent-glow);
    }

    .main-shell {
      flex: 1;
      margin-left: 58px;
      display: flex;
      flex-direction: column;
      min-width: 0;
    }

    /* Top Header Bar */
    .topbar {
      padding: 14px 32px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }
    .brand-word {
      display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 1.05rem;
    }
    .brand-check {
      width: 24px; height: 24px; border-radius: 7px;
      background: var(--accent-soft); color: var(--accent);
      display: grid; place-items: center; font-weight: 900; font-size: 13px;
    }
    .top-pill-cluster {
      display: flex; align-items: center; gap: 6px;
      background: var(--surface); border: 1px solid var(--border);
      padding: 4px 8px; border-radius: 999px;
    }
    .icon-chip {
      width: 30px; height: 30px; border-radius: 50%;
      display: grid; place-items: center; border: none; background: transparent;
      color: var(--text-soft); cursor: pointer; font-size: 14px;
    }
    .icon-chip:hover, .icon-chip.active { background: var(--surface-3); color: var(--accent); }
    .top-right { display: flex; align-items: center; gap: 10px; }
    .theme-select {
      background: var(--surface); border: 1px solid var(--border); color: var(--text-soft);
      border-radius: 999px; padding: 6px 12px; font-size: 0.78rem; cursor: pointer;
    }
    .avatar {
      width: 34px; height: 34px; border-radius: 50%;
      background: linear-gradient(135deg, #f472b6, #ec4899);
      color: #fff; font-weight: 800; font-size: 0.8rem;
      display: grid; place-items: center; letter-spacing: 0.03em;
    }

    /* Centered Navigation Pills (matching Overview / Applied / Manual / Brain / Settings) */
    .nav-tabs-wrap {
      display: flex; justify-content: center; padding: 4px 20px 18px;
    }
    .nav-tabs {
      display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
      background: var(--surface); border: 1px solid var(--border);
      padding: 5px; border-radius: 14px;
    }
    .nav-tab {
      display: inline-flex; align-items: center; gap: 8px;
      padding: 8px 16px; border-radius: 10px; border: none; background: transparent;
      color: var(--text-soft); font-size: 0.85rem; font-weight: 600; cursor: pointer;
      transition: all .15s ease;
    }
    .nav-tab:hover { color: var(--text); background: var(--surface-2); }
    .nav-tab.active {
      background: var(--surface-3); color: var(--text);
      box-shadow: inset 0 0 0 1px var(--border-hi);
    }
    .tab-badge {
      padding: 1px 8px; border-radius: 999px; font-size: 0.74rem; font-weight: 700;
      background: var(--accent); color: #041d12;
    }
    .tab-badge.amber { background: var(--amber); color: #1f1402; }
    .tab-badge.purple { background: #a855f7; color: #fff; }

    /* Main Content Container */
    .container {
      width: 100%; max-width: 1080px; margin: 0 auto; padding: 0 24px 48px;
    }
    .tab-panel { display: none; }
    .tab-panel.active { display: block; animation: fadeIn .18s ease; }
    @keyframes fadeIn { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }

    /* Hero Bento Card */
    .hero-card {
      position: relative; overflow: hidden;
      background:
        radial-gradient(540px circle at 92% 4%, var(--accent-glow), transparent 64%),
        var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 28px 30px;
      display: grid;
      grid-template-columns: 1.05fr 0.95fr;
      gap: 28px;
      margin-bottom: 18px;
    }
    @media (max-width: 860px) { .hero-card { grid-template-columns: 1fr; } }

    .eyebrow {
      font-size: 0.72rem; font-weight: 700; text-transform: uppercase;
      letter-spacing: 0.08em; color: var(--muted); margin-bottom: 6px;
    }
    .hero-role {
      font-size: 2.05rem; font-weight: 800; letter-spacing: -0.025em;
      margin: 0; line-height: 1.15;
    }
    .hero-loc {
      font-size: 1.25rem; color: var(--muted); font-weight: 600; margin-top: 2px; margin-bottom: 18px;
    }
    .live-status-row {
      display: flex; align-items: center; gap: 9px; font-size: 0.88rem; font-weight: 600;
    }
    .pulse-dot {
      width: 9px; height: 9px; border-radius: 50%; background: var(--accent);
      box-shadow: 0 0 10px var(--accent);
    }
    .pulse-dot.idle { background: var(--muted); box-shadow: none; }
    .pulse-dot.running { animation: pulse 1.4s infinite; }
    @keyframes pulse {
      0%, 100% { transform: scale(1); opacity: 1; }
      50% { transform: scale(1.35); opacity: 0.65; }
    }
    .hero-sub { font-size: 0.82rem; color: var(--text-soft); margin: 4px 0 10px; }
    .hero-meta { font-size: 0.78rem; color: var(--muted); margin-bottom: 18px; }
    .hero-meta strong { color: var(--text); }

    .cta-row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    .btn-emerald {
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      color: #032114; font-weight: 800; font-size: 0.86rem;
      border: none; border-radius: 999px; padding: 11px 22px; cursor: pointer;
      box-shadow: 0 6px 24px var(--accent-glow); transition: transform .12s ease, opacity .15s;
      display: inline-flex; align-items: center; gap: 8px;
    }
    .btn-emerald:hover:not(:disabled) { transform: translateY(-1px); }
    .btn-emerald:disabled { opacity: 0.5; cursor: not-allowed; }
    .btn-ghost {
      background: var(--surface-2); color: var(--text); font-weight: 600; font-size: 0.83rem;
      border: 1px solid var(--border-hi); border-radius: 999px; padding: 10px 18px; cursor: pointer;
      display: inline-flex; align-items: center; gap: 7px;
    }
    .btn-ghost:hover:not(:disabled) { background: var(--surface-3); }
    .btn-danger-pill {
      background: rgba(255, 93, 108, 0.14); color: var(--rose); font-weight: 700; font-size: 0.83rem;
      border: 1px solid rgba(255, 93, 108, 0.35); border-radius: 999px; padding: 10px 18px; cursor: pointer;
    }
    .btn-danger-pill:disabled { opacity: 0.4; cursor: not-allowed; }

    /* Hero Right Column: Giant Stat + 7-day Capsule Bar Chart */
    .hero-right { display: flex; flex-direction: column; justify-content: space-between; }
    .giant-num {
      font-size: 4.1rem; font-weight: 800; letter-spacing: -0.04em; line-height: 0.95; margin: 0;
    }
    .giant-label { font-size: 1rem; font-weight: 700; margin-top: 6px; }
    .giant-sub { font-size: 0.8rem; color: var(--text-soft); margin-top: 3px; }
    .giant-sub strong { color: var(--text); }

    .capsule-chart {
      display: grid; grid-template-columns: repeat(7, 1fr); gap: 10px;
      align-items: end; margin-top: 22px; padding-top: 8px;
    }
    .cap-col { display: flex; flex-direction: column; align-items: center; gap: 6px; }
    .cap-val { font-size: 0.72rem; color: var(--muted); font-weight: 600; }
    .cap-val.today { color: var(--accent); font-weight: 800; }
    .cap-track {
      width: 24px; height: 74px; display: flex; align-items: flex-end; justify-content: center;
    }
    .cap-bar {
      width: 22px; border-radius: 5px; background: #2c3533;
      min-height: 4px; transition: height .3s ease;
    }
    .cap-bar.today {
      background: var(--accent);
      box-shadow: 0 0 14px var(--accent-glow);
    }
    .cap-day { font-size: 0.7rem; color: var(--muted); font-weight: 600; }
    .cap-day.today { color: var(--text); font-weight: 800; }
    .week-summary { font-size: 0.74rem; color: var(--muted); margin-top: 10px; }
    .week-summary strong { color: var(--text); }

    /* Progress Strip Card */
    .progress-card {
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 16px; padding: 18px 20px; margin-bottom: 18px;
    }
    .progress-head {
      display: flex; align-items: baseline; gap: 10px; margin-bottom: 14px; flex-wrap: wrap;
    }
    .progress-head h3 { margin: 0; font-size: 0.94rem; font-weight: 700; }
    .progress-head span { font-size: 0.78rem; color: var(--muted); }
    .stage-grid {
      display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px;
    }
    @media (max-width: 780px) { .stage-grid { grid-template-columns: repeat(2, 1fr); } }
    .stage-box {
      background: var(--surface-2); border: 1px solid var(--border);
      border-radius: 12px; padding: 14px 16px; cursor: pointer;
      position: relative; overflow: hidden; transition: border-color .15s;
    }
    .stage-box:hover { border-color: var(--border-hi); }
    .stage-box.lit {
      background: linear-gradient(180deg, rgba(16, 185, 129, 0.08), var(--surface-2));
      border-color: rgba(16, 185, 129, 0.35);
    }
    .stage-num { font-size: 1.5rem; font-weight: 800; line-height: 1.1; }
    .stage-lbl { font-size: 0.74rem; color: var(--text-soft); margin-top: 4px; }
    .stage-line {
      height: 2px; background: var(--border); margin-top: 12px; border-radius: 2px;
    }
    .stage-box.lit .stage-line { background: var(--accent); }

    /* Bottom Action Bento Cards (Amber TO DO + Rose RELEARNING BRAIN) */
    .bottom-grid {
      display: grid; grid-template-columns: 1fr 1fr; gap: 18px; margin-bottom: 18px;
    }
    @media (max-width: 820px) { .bottom-grid { grid-template-columns: 1fr; } }

    .action-card {
      border-radius: 16px; padding: 22px 24px;
      border: 1px solid var(--border); position: relative; overflow: hidden;
      display: flex; flex-direction: column; justify-content: space-between;
    }
    .action-card.amber {
      background: radial-gradient(420px circle at 20% 0%, var(--amber-glow), transparent 60%), var(--surface);
      border-color: rgba(245, 185, 66, 0.28);
    }
    .action-card.rose {
      background: radial-gradient(420px circle at 20% 0%, var(--rose-glow), transparent 60%), var(--surface);
      border-color: rgba(255, 93, 108, 0.28);
    }
    .pill-tag {
      display: inline-block; padding: 3px 10px; border-radius: 6px;
      font-size: 0.68rem; font-weight: 800; letter-spacing: 0.06em; text-transform: uppercase;
      margin-bottom: 14px; width: fit-content;
    }
    .pill-tag.amber { background: rgba(245, 185, 66, 0.16); color: var(--amber); }
    .pill-tag.rose { background: rgba(255, 93, 108, 0.16); color: var(--rose); }

    .big-callout { font-size: 2.3rem; font-weight: 800; line-height: 1.05; margin: 0 0 6px; }
    .card-desc { font-size: 0.85rem; color: var(--text-soft); margin: 0 0 14px; }

    .mini-list { display: flex; flex-direction: column; gap: 8px; margin-bottom: 16px; }
    .mini-row {
      display: flex; align-items: center; justify-content: space-between;
      padding: 10px 14px; border-radius: 10px;
      background: rgba(255, 255, 255, 0.03); border: 1px solid var(--border);
      font-size: 0.82rem; color: var(--text-soft); cursor: pointer;
    }
    .mini-row:hover { border-color: var(--border-hi); color: var(--text); }

    .btn-amber {
      background: var(--amber); color: #1b1200; font-weight: 800; font-size: 0.84rem;
      border: none; border-radius: 999px; padding: 10px 18px; cursor: pointer; width: fit-content;
    }
    .btn-rose {
      background: var(--rose); color: #fff; font-weight: 800; font-size: 0.84rem;
      border: none; border-radius: 999px; padding: 10px 18px; cursor: pointer; width: fit-content;
    }

    /* Live Feed Strip & Generic Cards for Inner Tabs */
    .panel-card {
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 16px; padding: 20px 22px; margin-bottom: 18px;
    }
    .panel-head {
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      flex-wrap: wrap; margin-bottom: 14px;
    }
    .panel-head h3 { margin: 0; font-size: 1rem; font-weight: 700; }

    .console-box {
      background: #050807; border: 1px solid var(--border); border-radius: 12px;
      padding: 14px; font-family: "Cascadia Code", Consolas, monospace; font-size: 0.78rem;
      color: #b7c7c0; height: 260px; overflow-y: auto; white-space: pre-wrap; line-height: 1.5;
    }
    .table-wrap { overflow-x: auto; max-height: 460px; overflow-y: auto; }
    table { width: 100%; border-collapse: collapse; font-size: 0.84rem; }
    th {
      text-align: left; padding: 10px 12px; font-size: 0.72rem; text-transform: uppercase;
      letter-spacing: 0.05em; color: var(--muted); border-bottom: 1px solid var(--border);
      position: sticky; top: 0; background: var(--surface);
    }
    td { padding: 11px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }
    tr:hover td { background: rgba(255, 255, 255, 0.02); }

    .form-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 14px;
    }
    label { display: block; font-size: 0.72rem; font-weight: 700; color: var(--muted); margin-bottom: 5px; text-transform: uppercase; }
    input, select, textarea {
      width: 100%; background: var(--surface-2); border: 1px solid var(--border-hi);
      color: var(--text); border-radius: 10px; padding: 9px 12px; font-size: 0.85rem; font-family: inherit;
    }
    input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); }

    .cat-pills { display: flex; flex-wrap: wrap; gap: 6px; }
    .cat-pill {
      padding: 5px 12px; border-radius: 999px; font-size: 0.76rem; font-weight: 600;
      background: var(--surface-2); border: 1px solid var(--border); color: var(--text-soft); cursor: pointer;
    }
    .cat-pill.active { background: var(--accent); color: #041d12; border-color: var(--accent); }
    .msg-status { font-size: 0.8rem; color: var(--accent); margin-top: 8px; min-height: 18px; }
  </style>
</head>
<body>
  <!-- Slim Left Rail -->
  <aside class="left-rail">
    <div class="rail-logo" title="Jobris Autonomous Agent">J</div>
    <button class="rail-btn primary" title="Launch Live 50-App Run" onclick="launchLive50()">+</button>
    <button class="rail-btn active" id="rail-overview" title="Overview" onclick="switchTab('overview')">⊞</button>
    <button class="rail-btn" id="rail-applied" title="Applied Jobs" onclick="switchTab('applied')">✓</button>
    <button class="rail-btn" id="rail-review" title="To Do & Review" onclick="switchTab('review')">!</button>
    <button class="rail-btn" id="rail-brain" title="Relearning Brain" onclick="switchTab('brain')">🧠</button>
    <button class="rail-btn" id="rail-settings" title="Console & Settings" onclick="switchTab('settings')">⚙</button>
  </aside>

  <div class="main-shell">
    <!-- Top Header -->
    <header class="topbar">
      <div class="brand-word">
        <span class="brand-check">✔</span>
        <span>Jobris</span>
      </div>
      <div class="top-pill-cluster">
        <button class="icon-chip active" title="Overview" onclick="switchTab('overview')">◎</button>
        <button class="icon-chip" title="Applied" onclick="switchTab('applied')">💼</button>
        <button class="icon-chip" title="Live Console" onclick="switchTab('settings')">⌘</button>
        <button class="icon-chip" title="Relearning Brain" onclick="switchTab('brain')">⚡</button>
      </div>
      <div class="top-right">
        <select id="themeSelect" class="theme-select" onchange="setTheme(this.value)">
          <option value="emerald">Theme: Obsidian Emerald</option>
          <option value="sapphire">Theme: Midnight Sapphire</option>
          <option value="amethyst">Theme: Amethyst Pulse</option>
        </select>
        <div class="avatar" title="Aakash">AK</div>
      </div>
    </header>

    <!-- Centered Pill Tabs -->
    <nav class="nav-tabs-wrap">
      <div class="nav-tabs">
        <button class="nav-tab active" data-tab="overview" onclick="switchTab('overview')">🏠 Overview</button>
        <button class="nav-tab" data-tab="applied" onclick="switchTab('applied')">💼 Applied <span class="tab-badge" id="badgeApplied">0</span></button>
        <button class="nav-tab" data-tab="review" onclick="switchTab('review')">📝 To Do <span class="tab-badge amber" id="badgeReview">0</span></button>
        <button class="nav-tab" data-tab="brain" onclick="switchTab('brain')">🧠 Relearning <span class="tab-badge purple" id="badgeBrain">0</span></button>
        <button class="nav-tab" data-tab="settings" onclick="switchTab('settings')">⚙ Console & Config</button>
      </div>
    </nav>

    <main class="container">
      <!-- TAB 1: OVERVIEW -->
      <section id="tab-overview" class="tab-panel active">
        <div class="hero-card">
          <div>
            <div class="eyebrow">JOBRIS AUTONOMOUS REPORT</div>
            <h1 class="hero-role">AI Or ML Engineer</h1>
            <div class="hero-loc">Bengaluru · Remote & Hybrid</div>

            <div class="live-status-row">
              <span id="heroDot" class="pulse-dot idle"></span>
              <span id="heroStatus">Ready · Target 50 live applications</span>
            </div>
            <div class="hero-sub">Jobris operates visibly in Chromium on your screen — watch pitches & submissions live.</div>
            <div class="hero-meta">
              Engine <strong id="heroModel">gemini-3.5-flash-lite</strong> · Target Cap <strong><span id="heroCap">50</span>/day</strong> · Companies <strong><span id="heroCompanies">0</span></strong>
            </div>

            <div class="cta-row">
              <button id="btnLive50" class="btn-emerald" onclick="launchLive50()">Launch Live 50-App Run →</button>
              <button class="btn-ghost" onclick="switchTab('brain')">🧠 Teach Answers</button>
              <button id="btnStopHero" class="btn-danger-pill" onclick="stopAgent()" disabled>■ Stop</button>
            </div>
            <div id="heroActionMsg" class="msg-status"></div>
          </div>

          <div class="hero-right">
            <div>
              <div class="giant-num" id="heroGiantTotal">0</div>
              <div class="giant-label">roles processed in pipeline</div>
              <div class="giant-sub">
                <strong id="heroAppliedCount">0</strong> confirmed submissions and <strong id="heroReviewCount">0</strong> queued · <strong id="heroTodayCount">0</strong> applied today.
              </div>
            </div>

            <div>
              <div id="capsuleChart" class="capsule-chart"></div>
              <div class="week-summary"><strong id="weekTotal">0</strong> actions in the last 7 days</div>
            </div>
          </div>
        </div>

        <!-- 5-Stage Progress Strip -->
        <div class="progress-card">
          <div class="progress-head">
            <h3>Your progress</h3>
            <span id="progressSummaryText">Click any stage to inspect records or launch next action.</span>
          </div>
          <div class="stage-grid">
            <div class="stage-box lit" onclick="switchTab('applied')">
              <div class="stage-num" id="stApplied">0</div>
              <div class="stage-lbl">Applied Live</div>
              <div class="stage-line"></div>
            </div>
            <div class="stage-box lit" onclick="switchTab('applied')">
              <div class="stage-num" id="stDrafts">0</div>
              <div class="stage-lbl">AI Drafts</div>
              <div class="stage-line"></div>
            </div>
            <div class="stage-box lit" onclick="switchTab('applied')">
              <div class="stage-num" id="stCompanies">0</div>
              <div class="stage-lbl">Companies</div>
              <div class="stage-line"></div>
            </div>
            <div class="stage-box" id="stageReviewBox" onclick="switchTab('review')">
              <div class="stage-num" id="stReview">0</div>
              <div class="stage-lbl">To Do / Review</div>
              <div class="stage-line"></div>
            </div>
            <div class="stage-box lit" onclick="switchTab('brain')">
              <div class="stage-num" id="stLearned">0</div>
              <div class="stage-lbl">Learned Q&A</div>
              <div class="stage-line"></div>
            </div>
          </div>
        </div>

        <!-- Bottom 2 Action Cards -->
        <div class="bottom-grid">
          <div class="action-card amber">
            <div>
              <span class="pill-tag amber">TO DO</span>
              <div class="big-callout" id="todoCount">0</div>
              <p class="card-desc">blocked or unconfirmed items ready for review & one-click re-queue</p>
              <div id="todoReasons" class="mini-list"></div>
            </div>
            <div style="display:flex; gap:8px; flex-wrap:wrap;">
              <button class="btn-amber" onclick="requeueRetryable()">Re-queue Retryable →</button>
              <button class="btn-ghost" onclick="switchTab('review')">Inspect All</button>
            </div>
          </div>

          <div class="action-card rose">
            <div>
              <span class="pill-tag rose">RELEARNING ENGINE</span>
              <div class="big-callout" id="brainCallout">0</div>
              <p class="card-desc">screening answers learned automatically & locked for zero-touch auto-apply</p>
              <div id="brainPreviewList" class="mini-list"></div>
            </div>
            <button class="btn-rose" onclick="switchTab('brain')">Train & Edit Answers →</button>
          </div>
        </div>

        <!-- Live Browser Viewport + Telemetry Ticker -->
        <div class="bottom-grid">
          <div class="panel-card" style="margin-bottom:0;">
            <div class="panel-head">
              <h3>👁️ Live Wellfound Browser View</h3>
              <span id="liveFrameBadge" style="font-size:0.74rem; color:var(--accent); font-weight:600;">Waiting for stream...</span>
            </div>
            <div style="background:#050807; border:1px solid var(--border); border-radius:12px; overflow:hidden; height:220px; display:grid; place-items:center;">
              <img id="liveViewportImg" alt="Live Wellfound Chromium Stream" style="width:100%; height:100%; object-fit:contain; display:none;" />
              <div id="liveViewportPlaceholder" style="color:var(--muted); font-size:0.8rem; text-align:center; padding:16px;">
                Live Chromium screen stream appears automatically here while Jobris applies.
              </div>
            </div>
          </div>

          <div class="panel-card" style="margin-bottom:0;">
            <div class="panel-head">
              <h3>🖥️ Live Visual Browser Telemetry</h3>
              <button class="btn-ghost" style="padding:5px 12px; font-size:0.76rem;" onclick="switchTab('settings')">Open Full Console</button>
            </div>
            <div id="miniConsole" class="console-box" style="height:220px;">Waiting for live run telemetry...</div>
          </div>
        </div>
      </section>

      <!-- TAB 2: APPLIED -->
      <section id="tab-applied" class="tab-panel">
        <div class="panel-card">
          <div class="panel-head">
            <h3>💼 Applications & AI Pitches</h3>
            <span style="color:var(--muted); font-size:0.82rem;">Showing latest confirmed applications and dry-run pitch previews</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Status</th><th>Role</th><th>Company</th><th>Pitch Excerpt</th><th>Timestamp</th></tr></thead>
              <tbody id="appliedTableBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- TAB 3: MANUAL REVIEW / TO DO -->
      <section id="tab-review" class="tab-panel">
        <div class="panel-card">
          <div class="panel-head">
            <h3>📝 Blocked & Manual Review Queue</h3>
            <div style="display:flex; gap:8px;">
              <button class="btn-amber" style="padding:7px 14px;" onclick="requeueRetryable()">↻ Re-queue Retryable</button>
            </div>
          </div>
          <div id="reviewFilterPills" class="cat-pills" style="margin-bottom:14px;"></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Role & Company</th><th>Category</th><th>Reason</th><th>Actions</th></tr></thead>
              <tbody id="reviewTableBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- TAB 4: RELEARNING BRAIN -->
      <section id="tab-brain" class="tab-panel">
        <div class="panel-card">
          <div class="panel-head">
            <h3>🧠 Self-Learning Q&A Memory (Answer Once → Reuse Forever)</h3>
          </div>
          <div class="form-grid" style="grid-template-columns:1fr;">
            <div>
              <label for="qaQuestion">Screening Question / Prompt Pattern</label>
              <input id="qaQuestion" placeholder="e.g., Why do you want to join this startup or what is your expected CTC?" />
            </div>
            <div>
              <label for="qaAnswer">Golden Answer (Locked for Auto-Apply)</label>
              <textarea id="qaAnswer" rows="3" placeholder="Enter your crisp, factual answer..."></textarea>
            </div>
          </div>
          <div style="display:flex; gap:10px; align-items:center;">
            <button class="btn-emerald" style="padding:9px 18px;" onclick="saveLearnedQa()">Save & Lock Golden Answer</button>
            <span id="qaMsg" class="msg-status" style="margin:0;"></span>
          </div>
        </div>

        <div class="panel-card">
          <div class="panel-head">
            <h3>Saved & Auto-Learned Screening Answers</h3>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Source</th><th>Question</th><th>Answer</th><th>Used</th><th>Action</th></tr></thead>
              <tbody id="brainTableBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- TAB 5: CONSOLE & SETTINGS -->
      <section id="tab-settings" class="tab-panel">
        <div class="bottom-grid">
          <div class="panel-card" style="margin-bottom:0;">
            <div class="panel-head"><h3>🚀 Agent Run Settings</h3></div>
            <div class="form-grid">
              <div>
                <label for="cfgMode">Execution Mode</label>
                <select id="cfgMode">
                  <option value="run">LIVE (Visible Chrome + Submit)</option>
                  <option value="dry_run">DRY-RUN (Draft Only)</option>
                  <option value="login">Login Browser Only</option>
                </select>
              </div>
              <div>
                <label for="cfgCap">Target Cap (Applications)</label>
                <input id="cfgCap" type="number" min="1" max="100" value="50" />
              </div>
              <div>
                <label for="cfgPages">Pages Per Search URL</label>
                <input id="cfgPages" type="number" min="1" max="10" value="3" />
              </div>
            </div>
            <div class="cta-row">
              <button id="btnStartCustom" class="btn-emerald" style="padding:9px 18px;" onclick="startCustomRun()">▶ Start Agent</button>
              <button id="btnStopCustom" class="btn-danger-pill" style="padding:9px 18px;" onclick="stopAgent()" disabled>■ Stop</button>
            </div>
            <div id="cfgRunMsg" class="msg-status"></div>
          </div>

          <div class="panel-card" style="margin-bottom:0;">
            <div class="panel-head"><h3>✨ Gemini 3.x / LLM Engine</h3></div>
            <div class="form-grid">
              <div>
                <label for="llmProvider">Provider</label>
                <select id="llmProvider" onchange="onProviderChange()">
                  <option value="gemini">Google Gemini</option>
                  <option value="openrouter">OpenRouter</option>
                </select>
              </div>
              <div>
                <label for="llmModel">Model</label>
                <select id="llmModel">
                  <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite</option>
                  <option value="gemini-3.8-flash">gemini-3.8-flash</option>
                  <option value="gemini-4-hydrogen">gemini-4-hydrogen</option>
                  <option value="openrouter/auto">openrouter/auto</option>
                </select>
              </div>
              <div>
                <label for="llmKey">API Key (leave blank to keep)</label>
                <input id="llmKey" type="password" placeholder="Paste API key..." />
              </div>
            </div>
            <div class="cta-row">
              <button class="btn-ghost" onclick="saveLlm()">Save Config</button>
              <button class="btn-emerald" style="padding:9px 18px;" onclick="testLlm()">Test Connection</button>
            </div>
            <div id="llmMsg" class="msg-status"></div>
          </div>
        </div>

        <div class="panel-card" style="margin-top:18px;">
          <div class="panel-head"><h3>🖥️ Full Agent Telemetry Console</h3></div>
          <div id="fullConsole" class="console-box" style="height:360px;">Waiting for logs...</div>
        </div>
      </section>
    </main>
  </div>

  <script>
    let currentTab = 'overview';
    let selectedCategory = 'ALL';

    function esc(s) {
      return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function setTheme(name) {
      document.documentElement.setAttribute('data-theme', name);
      localStorage.setItem('jobris_theme', name);
    }
    const savedTheme = localStorage.getItem('jobris_theme');
    if (savedTheme) {
      setTheme(savedTheme);
      document.getElementById('themeSelect').value = savedTheme;
    }

    function switchTab(tab) {
      currentTab = tab;
      document.querySelectorAll('.tab-panel').forEach(el => el.classList.remove('active'));
      document.getElementById('tab-' + tab).classList.add('active');
      document.querySelectorAll('.nav-tab').forEach(el => el.classList.toggle('active', el.dataset.tab === tab));
      document.querySelectorAll('.rail-btn[id^="rail-"]').forEach(el => el.classList.remove('active'));
      const railEl = document.getElementById('rail-' + tab);
      if (railEl) railEl.classList.add('active');
    }

    function onProviderChange() {
      const p = document.getElementById('llmProvider').value;
      const m = document.getElementById('llmModel');
      if (p === 'gemini' && m.value.startsWith('openrouter')) m.value = 'gemini-3.5-flash-lite';
      if (p === 'openrouter' && !m.value.startsWith('openrouter')) m.value = 'openrouter/auto';
    }

    async function postJson(url, body) {
      const res = await fetch(url, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body || {})
      });
      return res.json();
    }

    async function launchLive50() {
      const cap = parseInt(document.getElementById('cfgCap').value || '50', 10);
      const pages = parseInt(document.getElementById('cfgPages').value || '3', 10);
      const res = await postJson('/api/start', { mode: 'run', daily_cap: cap, max_pages: pages });
      document.getElementById('heroActionMsg').textContent = res.ok
        ? 'Live Chromium browser launching! Watch Wellfound automation on your desktop.'
        : (res.error || 'Could not start.');
      refreshState();
    }

    async function startCustomRun() {
      const mode = document.getElementById('cfgMode').value;
      const daily_cap = parseInt(document.getElementById('cfgCap').value || '50', 10);
      const max_pages = parseInt(document.getElementById('cfgPages').value || '3', 10);
      const res = await postJson('/api/start', { mode, daily_cap, max_pages });
      document.getElementById('cfgRunMsg').textContent = res.ok ? res.message : (res.error || 'Error');
      refreshState();
    }

    async function stopAgent() {
      await postJson('/api/stop', {});
      refreshState();
    }

    async function requeueRetryable() {
      const res = await postJson('/api/manual-review/clear-retryable', {});
      document.getElementById('heroActionMsg').textContent = `Re-queued ${res.removed || 0} retryable item(s) for fresh applying.`;
      refreshState();
    }

    async function requeueCategory(cat) {
      const res = await postJson('/api/manual-review/clear-category', { category: cat });
      document.getElementById('heroActionMsg').textContent = `Re-queued ${res.removed || 0} '${cat}' item(s).`;
      refreshState();
    }

    async function deleteReview(jobUrl) {
      await postJson('/api/manual-review/delete', { job_url: jobUrl });
      refreshState();
    }

    async function saveLearnedQa() {
      const question_raw = document.getElementById('qaQuestion').value.trim();
      const answer = document.getElementById('qaAnswer').value.trim();
      const res = await postJson('/api/learned-qa/save', { question_raw, answer });
      document.getElementById('qaMsg').textContent = res.ok ? 'Saved & locked into Relearning Brain ✓' : (res.error || 'Error');
      if (res.ok) {
        document.getElementById('qaQuestion').value = '';
        document.getElementById('qaAnswer').value = '';
      }
      refreshState();
    }

    function editQa(qRaw, ans) {
      document.getElementById('qaQuestion').value = qRaw;
      document.getElementById('qaAnswer').value = ans;
      switchTab('brain');
      document.getElementById('qaAnswer').focus();
    }

    async function deleteQa(id) {
      await postJson('/api/learned-qa/delete', { id });
      refreshState();
    }

    async function saveLlm() {
      const provider = document.getElementById('llmProvider').value;
      const model = document.getElementById('llmModel').value;
      const api_key = document.getElementById('llmKey').value.trim();
      const res = await postJson('/api/config', { provider, model, api_key });
      document.getElementById('llmMsg').textContent = res.ok ? `Saved ${res.provider}/${res.model}` : (res.error || 'Error');
      document.getElementById('llmKey').value = '';
      refreshState();
    }

    async function testLlm() {
      const provider = document.getElementById('llmProvider').value;
      const model = document.getElementById('llmModel').value;
      const api_key = document.getElementById('llmKey').value.trim();
      document.getElementById('llmMsg').textContent = 'Testing connection...';
      const res = await postJson('/api/test-llm', { provider, model, api_key });
      document.getElementById('llmMsg').textContent = res.message || (res.ok ? 'Connected' : 'Failed');
    }

    function renderCapsuleChart(series) {
      const days = series && series.length ? series : [];
      const maxVal = Math.max(1, ...days.map(d => d.total || 0));
      let weekSum = 0;
      document.getElementById('capsuleChart').innerHTML = days.map(d => {
        const val = d.total || 0;
        weekSum += val;
        const pct = val > 0 ? Math.max(12, Math.round((val / maxVal) * 70)) : 4;
        const cls = d.is_today ? ' today' : '';
        return `
          <div class="cap-col">
            <div class="cap-val${cls}">${val}</div>
            <div class="cap-track">
              <div class="cap-bar${cls}" style="height:${pct}px" title="${esc(d.date)}: ${val} actions (${d.applied} applied, ${d.dry_run} drafts)"></div>
            </div>
            <div class="cap-day${cls}">${esc(d.label)}</div>
          </div>`;
      }).join('');
      document.getElementById('weekTotal').textContent = weekSum;
    }

    async function refreshState() {
      try {
        const res = await fetch('/api/state');
        const data = await res.json();
        const stats = data.stats || {};
        const cap = data.daily_cap || 50;
        const appliedTotal = stats.applied_total || 0;
        const appliedToday = stats.applied_today || 0;
        const dryTotal = stats.dry_run_total || 0;
        const reviewTotal = stats.manual_review_total || 0;
        const learnedTotal = stats.learned_qa_total || 0;
        const companiesTotal = stats.companies_applied || 0;

        // Badges & KPIs
        document.getElementById('badgeApplied').textContent = appliedTotal;
        document.getElementById('badgeReview').textContent = reviewTotal;
        document.getElementById('badgeBrain').textContent = learnedTotal;

        const dot = document.getElementById('heroDot');
        dot.className = 'pulse-dot ' + (data.running ? 'running' : 'idle');
        document.getElementById('heroStatus').textContent = data.running
          ? `${data.status_label} · ${appliedToday}/${cap} live today`
          : `Ready · Target ${cap} applications (${appliedToday}/${cap} done today)`;

        const llm = data.llm || {};
        document.getElementById('heroModel').textContent = `${llm.provider || 'gemini'}/${llm.model || 'gemini-3.5-flash-lite'}`;
        document.getElementById('heroCap').textContent = cap;
        document.getElementById('heroCompanies').textContent = companiesTotal;

        document.getElementById('heroGiantTotal').textContent = (appliedTotal + dryTotal + reviewTotal).toLocaleString();
        document.getElementById('heroAppliedCount').textContent = appliedTotal;
        document.getElementById('heroReviewCount').textContent = reviewTotal;
        document.getElementById('heroTodayCount').textContent = appliedToday;

        document.getElementById('stApplied').textContent = appliedTotal;
        document.getElementById('stDrafts').textContent = dryTotal;
        document.getElementById('stCompanies').textContent = companiesTotal;
        document.getElementById('stReview').textContent = reviewTotal;
        document.getElementById('stLearned').textContent = learnedTotal;
        document.getElementById('stageReviewBox').classList.toggle('lit', reviewTotal === 0);

        document.getElementById('btnLive50').disabled = data.running;
        document.getElementById('btnStartCustom').disabled = data.running;
        document.getElementById('btnStopHero').disabled = !data.running;
        document.getElementById('btnStopCustom').disabled = !data.running;

        renderCapsuleChart(data.daily_activity || []);

        // Bottom Left TO DO card
        document.getElementById('todoCount').textContent = reviewTotal;
        const summary = data.manual_review_summary || {};
        const reasonRows = Object.entries(summary).slice(0, 3).map(([cat, cnt]) => `
          <div class="mini-row" onclick="requeueCategory('${esc(cat)}')" title="Click to re-queue ${esc(cat)} items">
            <span><strong>${cnt}</strong> ${esc(cat)}</span>
            <span>Re-queue →</span>
          </div>
        `).join('');
        document.getElementById('todoReasons').innerHTML = reasonRows || '<div class="mini-row"><span>All clear — zero blocked jobs!</span><span>✓</span></div>';

        // Bottom Right RELEARNING card
        document.getElementById('brainCallout').textContent = learnedTotal;
        const qaList = data.learned_qa || [];
        document.getElementById('brainPreviewList').innerHTML = qaList.slice(0, 2).map(q => `
          <div class="mini-row" onclick="switchTab('brain')">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:85%;">${esc(q.question_raw)}</span>
            <span>${esc(q.source)}</span>
          </div>
        `).join('') || `<div class="mini-row" onclick="switchTab('brain')"><span>Teach Jobris your first custom screening answer</span><span>→</span></div>`;

        // Consoles & Live Viewport Stream
        const img = document.getElementById('liveViewportImg');
        const ph = document.getElementById('liveViewportPlaceholder');
        const fBadge = document.getElementById('liveFrameBadge');
        if (data.frame_ts) {
          img.src = '/api/live-frame?t=' + encodeURIComponent(data.frame_ts);
          img.style.display = 'block';
          ph.style.display = 'none';
          fBadge.textContent = data.running ? 'LIVE STREAM' : 'Last Captured Frame';
        }
        const logText = (data.logs || []).join('\\n') || 'Ready. Click Launch Live 50-App Run to watch visible Wellfound automation.';
        ['miniConsole', 'fullConsole'].forEach(id => {
          const el = document.getElementById(id);
          const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 28;
          el.textContent = logText;
          if (atBottom) el.scrollTop = el.scrollHeight;
        });

        // Applied Table
        const applied = data.applied_jobs || [];
        document.getElementById('appliedTableBody').innerHTML = applied.map(a => `
          <tr>
            <td><span class="tab-badge ${a.status === 'applied' ? '' : 'amber'}">${esc(a.status)}</span></td>
            <td><a href="${esc(a.job_url)}" target="_blank">${esc(a.role)}</a></td>
            <td>${esc(a.company)}</td>
            <td><small style="color:var(--text-soft)">${esc((a.pitch_used || '').slice(0, 120))}${(a.pitch_used || '').length > 120 ? '...' : ''}</small></td>
            <td><small style="color:var(--muted)">${esc(a.applied_at)}</small></td>
          </tr>
        `).join('') || '<tr><td colspan="5" style="text-align:center;color:var(--muted);padding:24px;">No applications logged yet.</td></tr>';

        // Review Table
        const cats = ['ALL', ...Object.keys(summary)];
        document.getElementById('reviewFilterPills').innerHTML = cats.map(c => {
          const cnt = c === 'ALL' ? reviewTotal : summary[c];
          return `<span class="cat-pill ${selectedCategory === c ? 'active' : ''}" onclick="selectedCategory='${esc(c)}';refreshState()">${esc(c)} (${cnt})</span>`;
        }).join('');
        const filtered = (data.manual_review || []).filter(i => selectedCategory === 'ALL' || i.category === selectedCategory);
        document.getElementById('reviewTableBody').innerHTML = filtered.map(i => `
          <tr>
            <td><a href="${esc(i.job_url)}" target="_blank">${esc(i.role)}</a><br><small style="color:var(--muted)">${esc(i.company)}</small></td>
            <td><span class="tab-badge amber">${esc(i.category)}</span></td>
            <td><small style="color:var(--text-soft)">${esc(i.reason)}</small></td>
            <td><button class="btn-ghost" style="padding:4px 10px;font-size:0.74rem;" onclick="deleteReview('${esc(i.job_url)}')">Re-queue</button></td>
          </tr>
        `).join('') || '<tr><td colspan="4" style="text-align:center;color:var(--muted);padding:24px;">Queue empty!</td></tr>';

        // Relearning Table
        document.getElementById('brainTableBody').innerHTML = qaList.map(q => `
          <tr>
            <td><span class="tab-badge ${q.source === 'user' ? '' : 'purple'}">${esc(q.source)}</span></td>
            <td><strong>${esc(q.question_raw)}</strong></td>
            <td><small style="color:var(--text-soft)">${esc(q.answer)}</small></td>
            <td>${q.times_used || 1}×</td>
            <td style="white-space:nowrap;">
              <button class="btn-ghost" style="padding:4px 10px;font-size:0.74rem;" onclick="editQa('${esc(q.question_raw)}','${esc(q.answer)}')">Edit</button>
              <button class="btn-danger-pill" style="padding:4px 10px;font-size:0.74rem;" onclick="deleteQa(${q.id})">✕</button>
            </td>
          </tr>
        `).join('') || '<tr><td colspan="5" style="text-align:center;color:var(--muted);padding:24px;">Jobris will automatically store screening Q&As here as it applies live, or you can teach answers above.</td></tr>';
      } catch (e) {
        console.error(e);
      }
    }

    refreshState();
    setInterval(refreshState, 1500);
  </script>
</body>
</html>
"""


class DashboardController:
    """Thread-safe controller coordinating DB state, LLM config, and background agent runs."""

    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or DatabaseManager()
        self._lock = threading.Lock()
        self._logs: deque[str] = deque(maxlen=250)
        self._session_drafts: list[dict[str, Any]] = []
        self._worker: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._mode_label = "Idle"
        self._daily_cap = DAILY_APPLICATION_CAP
        self._latest_frame: bytes | None = None
        self._frame_ts: int = 0

    def _on_frame(self, frame_bytes: bytes) -> None:
        with self._lock:
            self._latest_frame = frame_bytes
            self._frame_ts = int(datetime.now().timestamp() * 1000)

    def get_latest_frame(self) -> bytes | None:
        with self._lock:
            return self._latest_frame

    def log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{ts}] {message}")

    def _on_draft(self, draft: DryRunDraft) -> None:
        ctx = draft.role_context
        record = {
            "job_url": ctx.job_url,
            "company_name": ctx.company_name,
            "role_title": ctx.role_title,
            "hiring_contact_name": ctx.hiring_contact_name,
            "cover_note": draft.cover_note,
            "screening_answers": draft.screening_answers,
            "model_used": draft.model_used,
            "submit_ready": draft.submit_ready,
            "blocking_reason": draft.blocking_reason,
        }
        with self._lock:
            self._session_drafts.insert(0, record)
            self._session_drafts = self._session_drafts[:30]

    @staticmethod
    def _write_env(updates: dict[str, str]) -> None:
        """Persist non-empty config settings to .env and os.environ cleanly."""
        load_env_file(ENV_PATH)
        existing: dict[str, str] = {}
        if ENV_PATH.exists():
            for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    k, v = stripped.split("=", 1)
                    existing[k.strip()] = v.strip()

        for key, val in updates.items():
            if val:
                existing[key] = val
                os.environ[key] = val

        lines = [f"{k}={v}" for k, v in existing.items()]
        ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def save_llm_config(self, provider: str, model: str, api_key: str) -> dict[str, Any]:
        if provider not in ("gemini", "openrouter", "ollama"):
            return {"ok": False, "error": f"Unsupported provider: {provider}"}

        updates: dict[str, str] = {"LLM_PROVIDER": provider}
        if model:
            updates["LLM_MODEL"] = model
        if api_key:
            if provider == "gemini":
                updates["GEMINI_API_KEY"] = api_key
            elif provider == "openrouter":
                updates["OPENROUTER_API_KEY"] = api_key

        self._write_env(updates)
        # Clear LLM_MODEL from environ if blank so provider default takes over cleanly
        if not model:
            os.environ.pop("LLM_MODEL", None)

        resolved = LLMConfig(provider=provider, model=model, api_key=api_key).resolved()
        self.log(f"Saved LLM config: {resolved.provider}/{resolved.model}")
        return {"ok": True, "provider": resolved.provider, "model": resolved.model}

    def test_llm(self, provider: str, model: str, api_key: str) -> dict[str, Any]:
        cfg = LLMConfig(provider=provider, model=model, api_key=api_key)
        pg = PitchGenerator(llm_config=cfg)
        ok, msg, elapsed = pg.health_check(timeout_seconds=15.0)
        self.log(f"LLM test: {msg}")
        return {"ok": ok, "message": msg, "elapsed": elapsed}

    def is_running(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self.is_running():
                return {"ok": False, "error": f"Agent is already active ({self._mode_label})."}

            raw_mode = payload.get("mode")
            if raw_mode in ("login", "dry_run", "run"):
                mode = str(raw_mode)
            elif "dry_run" in payload:
                mode = "dry_run" if bool(payload.get("dry_run")) else "run"
            else:
                mode = "run"

            provider = str(payload.get("provider") or LLMConfig().provider)
            model = str(payload.get("model") or "")
            api_key = str(payload.get("api_key") or "")
            if api_key:
                self.save_llm_config(provider, model, api_key)

            daily_cap = int(payload.get("daily_cap") or DAILY_APPLICATION_CAP)
            max_pages = int(payload.get("max_pages") or 3)
            portal = str(payload.get("portal") or "wellfound").lower()
            query = str(payload.get("query") or "").strip()
            location = str(payload.get("location") or "").strip()
            search_urls = payload.get("search_urls") or WELLFOUND_SEARCH_URLS
            filter_relevant_only = bool(payload.get("filter_relevant_only", True))
            allow_fallback = bool(payload.get("allow_fallback", True))

            self._daily_cap = daily_cap
            self._stop_event.clear()
            self._session_drafts = []
            portal_tag = "LinkedIn Assist" if portal == "linkedin" else "Wellfound"
            self._mode_label = {
                "login": f"{portal_tag} Login Open",
                "dry_run": f"{portal_tag} Dry-Run",
                "run": f"{portal_tag} Live" if portal == "wellfound" else "LinkedIn Assist Prefill",
            }[mode]

            llm_cfg = LLMConfig(provider=provider, model=model, api_key=api_key)
            pg = PitchGenerator(llm_config=llm_cfg, allow_fallback=allow_fallback)

            if portal == "linkedin":
                linkedin = LinkedInAdapter(
                    db=self.db,
                    pitch_generator=pg,
                    assist_mode=True,
                    session_cap=daily_cap,
                    on_event=self.log,
                    on_frame=self._on_frame,
                    stop_event=self._stop_event,
                )

                def _runner() -> None:
                    try:
                        if mode == "login":
                            linkedin.login_mode(interactive_stdin=False)
                        elif mode == "dry_run":
                            linkedin.run(dry_run=True, query=query, location=location)
                        else:
                            linkedin.run(dry_run=False, query=query, location=location)
                    except Exception as exc:
                        self.log(f"LinkedIn adapter error: {exc}")
                    finally:
                        with self._lock:
                            self._mode_label = "Idle"
            else:
                agent = WellfoundAgent(
                    db=self.db,
                    pitch_generator=pg,
                    daily_cap=daily_cap,
                    search_urls=search_urls,
                    max_pages_per_url=max_pages,
                    filter_relevant_only=filter_relevant_only,
                    on_dry_run_draft=self._on_draft,
                    on_event=self.log,
                    on_frame=self._on_frame,
                    stop_event=self._stop_event,
                )

                def _runner() -> None:
                    try:
                        if mode == "login":
                            agent.login_mode(interactive_stdin=False)
                        elif mode == "dry_run":
                            agent.run(dry_run=True)
                        else:
                            agent.run(dry_run=False)
                    except Exception as exc:
                        self.log(f"Agent error: {exc}")
                    finally:
                        with self._lock:
                            self._mode_label = "Idle"

            self._worker = threading.Thread(target=_runner, daemon=True)
            self._worker.start()
            return {"ok": True, "message": f"Started {self._mode_label}."}

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        self.log("Stop signal sent — waiting for current step to finish...")
        return {"ok": True}

    def get_state(self) -> dict[str, Any]:
        cfg = LLMConfig().resolved()
        running = self.is_running()
        with self._lock:
            logs = list(self._logs)
            session_drafts = list(self._session_drafts)
            status_label = self._mode_label if running else "Idle"
            stopping = running and self._stop_event.is_set()
            daily_cap = self._daily_cap

        return {
            "running": running,
            "stopping": stopping,
            "status_label": "Stopping..." if stopping else status_label,
            "daily_cap": daily_cap,
            "frame_ts": self._frame_ts,
            "llm": {
                "provider": cfg.provider,
                "model": cfg.model,
                "has_key": bool(cfg.api_key),
                "has_gemini_key": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
                "has_openrouter_key": bool(os.getenv("OPENROUTER_API_KEY")),
            },
            "stats": self.db.get_stats(),
            "daily_activity": self.db.get_daily_activity(days=7),
            "learned_qa": self.db.get_learned_qa_list(limit=120),
            "logs": logs,
            "session_drafts": session_drafts,
            "applied_jobs": self.db.get_recent_applied(limit=80),
            "manual_review": self.db.get_manual_review_items(limit=80),
            "manual_review_summary": self.db.get_manual_review_summary(),
            "profile": {
                "name": CANDIDATE_PROFILE.name,
                "email": CANDIDATE_PROFILE.email,
                "summary": CANDIDATE_PROFILE.summary,
                "portfolio_url": CANDIDATE_PROFILE.portfolio_url,
                "github_url": CANDIDATE_PROFILE.github_url,
                "linkedin_url": CANDIDATE_PROFILE.linkedin_url,
            },
            "modules": EXPERIENCE_MODULES,
        }


def make_handler(controller: DashboardController):
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_cors_headers(self) -> None:
            origin = self.headers.get("Origin") or "*"
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin, Access-Control-Request-Private-Network")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
            # Allow the hosted Netlify page (public origin) to reach this local server in Chromium
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.end_headers()

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw) if raw else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/" or path == "/index.html":
                web_index = BASE_DIR / "web" / "index.html"
                if web_index.exists():
                    body = web_index.read_bytes()
                else:
                    body = HTML_TEMPLATE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/state":
                self._send_json(HTTPStatus.OK, controller.get_state())
                return
            if path == "/api/live-frame":
                frame = controller.get_latest_frame()
                if not frame:
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self._send_cors_headers()
                    self.end_headers()
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(frame)))
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(frame)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                payload = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return

            if path == "/api/config":
                res = controller.save_llm_config(
                    str(payload.get("provider", "gemini")),
                    str(payload.get("model", "")),
                    str(payload.get("api_key", "")),
                )
                self._send_json(HTTPStatus.OK, res)
                return
            if path == "/api/test-llm":
                res = controller.test_llm(
                    str(payload.get("provider", "gemini")),
                    str(payload.get("model", "")),
                    str(payload.get("api_key", "")),
                )
                self._send_json(HTTPStatus.OK, res)
                return
            if path == "/api/start":
                res = controller.start(payload)
                self._send_json(HTTPStatus.OK, res)
                return
            if path == "/api/stop":
                self._send_json(HTTPStatus.OK, controller.stop())
                return
            if path == "/api/manual-review/delete":
                job_url = str(payload.get("job_url", ""))
                if job_url:
                    controller.db.remove_manual_review_item(job_url)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if path == "/api/manual-review/clear-category":
                category = str(payload.get("category", ""))
                removed = controller.db.clear_manual_review_by_category(category) if category else 0
                controller.log(f"Re-queued {removed} '{category}' manual_review item(s).")
                self._send_json(HTTPStatus.OK, {"ok": True, "removed": removed})
                return
            if path == "/api/manual-review/clear-retryable":
                removed = controller.db.clear_retryable_manual_review()
                controller.log(f"Re-queued {removed} retryable manual_review item(s).")
                self._send_json(HTTPStatus.OK, {"ok": True, "removed": removed})
                return
            if path == "/api/learned-qa/save":
                q_raw = str(payload.get("question_raw", "")).strip()
                ans = str(payload.get("answer", "")).strip()
                res = controller.db.upsert_learned_qa(q_raw, ans, source="user")
                if res.get("ok"):
                    controller.log(f"Relearned golden answer for: {q_raw[:60]}")
                self._send_json(HTTPStatus.OK, res)
                return
            if path == "/api/learned-qa/delete":
                qa_id = int(payload.get("id") or 0)
                if qa_id:
                    controller.db.delete_learned_qa(qa_id)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

    return DashboardHandler


def run_dashboard(
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    """Start the local Agent Ambo web server until Ctrl+C."""
    controller = DashboardController()
    server = ThreadingHTTPServer((host, port), make_handler(controller))
    url = f"http://{host}:{port}"
    print(f"\nAgent Ambo Web Dashboard running at: {url}\nPress Ctrl+C to stop.\n", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop()
        server.server_close()
