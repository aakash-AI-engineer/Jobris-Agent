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

from config import (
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
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Jobris · Agent Ambo for Wellfound</title>
  <style>
    :root {
      --bg: #0b0f19;
      --panel: #121826;
      --panel-2: #192234;
      --border: #263248;
      --text: #e6edf7;
      --muted: #93a4be;
      --accent: #6366f1;
      --accent-hover: #7c7ff5;
      --green: #10b981;
      --amber: #f59e0b;
      --red: #ef4444;
      --blue: #38bdf8;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    a { color: var(--blue); text-decoration: none; }
    a:hover { text-decoration: underline; }
    .wrap { max-width: 1320px; margin: 0 auto; padding: 20px; }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding-bottom: 16px;
      border-bottom: 1px solid var(--border);
      margin-bottom: 20px;
    }
    .brand { display: flex; align-items: center; gap: 12px; }
    .logo {
      width: 38px; height: 38px; border-radius: 10px;
      background: linear-gradient(135deg, #6366f1, #22d3ee);
      display: grid; place-items: center; font-weight: 800; color: #08101f;
    }
    .brand h1 { margin: 0; font-size: 1.15rem; }
    .brand p { margin: 0; font-size: 0.85rem; color: var(--muted); }
    .status-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .pill {
      display: inline-flex; align-items: center; gap: 6px;
      padding: 6px 12px; border-radius: 999px; font-size: 0.82rem; font-weight: 600;
      background: var(--panel-2); border: 1px solid var(--border);
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
    .dot.running { background: var(--green); box-shadow: 0 0 8px var(--green); }
    .dot.stopping { background: var(--amber); }

    .metrics {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
      margin-bottom: 20px;
    }
    .metric {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px 16px;
    }
    .metric .label { font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
    .metric .val { font-size: 1.6rem; font-weight: 700; margin-top: 4px; }

    .grid {
      display: grid;
      grid-template-columns: 390px 1fr;
      gap: 18px;
      align-items: start;
    }
    @media (max-width: 960px) {
      .grid { grid-template-columns: 1fr; }
    }

    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 16px;
      margin-bottom: 16px;
    }
    .card h2 { margin: 0 0 12px; font-size: 1rem; display: flex; align-items: center; justify-content: space-between; }
    .field { margin-bottom: 12px; }
    .field label { display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 5px; }
    input[type="text"], input[type="password"], input[type="number"], select {
      width: 100%;
      padding: 9px 11px;
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      color: var(--text);
      font-size: 0.88rem;
    }
    input:focus, select:focus { outline: 2px solid var(--accent); border-color: transparent; }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .check-row { display: flex; align-items: center; gap: 8px; font-size: 0.84rem; margin: 8px 0; color: var(--text); }
    .check-row input { width: auto; }
    .hint {
      font-size: 0.78rem; color: var(--muted); background: rgba(99,102,241,0.08);
      border: 1px solid rgba(99,102,241,0.25); border-radius: 8px; padding: 9px 10px; margin-bottom: 12px;
    }
    .btn-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
    button {
      cursor: pointer; border: none; border-radius: 8px; padding: 9px 14px;
      font-size: 0.85rem; font-weight: 600; transition: 0.15s ease;
      background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    }
    button:hover:not(:disabled) { background: #222d44; }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .btn-primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    .btn-primary:hover:not(:disabled) { background: var(--accent-hover); }
    .btn-green { background: #059669; border-color: #059669; color: #fff; }
    .btn-green:hover:not(:disabled) { background: #10b981; }
    .btn-red { background: #b91c1c; border-color: #b91c1c; color: #fff; }
    .btn-red:hover:not(:disabled) { background: #dc2626; }
    .btn-sm { padding: 5px 10px; font-size: 0.78rem; }

    .tabs { display: flex; flex-wrap: wrap; gap: 8px; border-bottom: 1px solid var(--border); padding-bottom: 10px; margin-bottom: 14px; }
    .tab-btn { background: transparent; border: 1px solid transparent; color: var(--muted); }
    .tab-btn.active { background: var(--panel-2); border-color: var(--border); color: var(--text); }
    .tab-pane { display: none; }
    .tab-pane.active { display: block; }

    .log-box {
      background: #080c14; border: 1px solid var(--border); border-radius: 10px;
      padding: 12px; height: 240px; overflow-y: auto;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.8rem; color: #cbd5e1; white-space: pre-wrap;
    }
    .item-card {
      background: var(--panel-2); border: 1px solid var(--border);
      border-radius: 10px; padding: 12px; margin-bottom: 10px;
    }
    .item-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; }
    .item-title { font-weight: 700; font-size: 0.94rem; }
    .badge {
      padding: 2px 8px; border-radius: 999px; font-size: 0.72rem; font-weight: 700; text-transform: uppercase;
    }
    .badge-applied { background: rgba(16,185,129,0.18); color: #34d399; }
    .badge-dry_run { background: rgba(56,189,248,0.18); color: #38bdf8; }
    .badge-blocked { background: rgba(245,158,11,0.18); color: #fbbf24; }
    .pitch-pre {
      margin: 8px 0 0; padding: 10px; border-radius: 8px;
      background: #0b101b; border: 1px solid var(--border);
      font-size: 0.84rem; white-space: pre-wrap; color: #dbeafe;
    }
    .qa-pair { margin-top: 8px; font-size: 0.82rem; }
    .qa-pair strong { color: var(--amber); }
    .msg-status { font-size: 0.82rem; margin-top: 8px; min-height: 20px; }
    .ok { color: #34d399; }
    .err { color: #f87171; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <div class="logo">JA</div>
        <div>
          <h1>Jobris · Agent Ambo</h1>
          <p id="candidate-line">Aakash Karthikairaja · Wellfound AI/ML Auto-Apply</p>
        </div>
      </div>
      <div class="status-bar">
        <span class="pill"><span id="status-dot" class="dot"></span><span id="status-text">Idle</span></span>
        <span class="pill">Active LLM: <strong id="active-llm">—</strong></span>
        <button id="btn-stop" class="btn-red btn-sm" onclick="stopAgent()" disabled>Stop Agent</button>
      </div>
    </header>

    <section class="metrics">
      <div class="metric"><div class="label">Applied Today</div><div class="val" id="m-today">0 / 25</div></div>
      <div class="metric"><div class="label">Total Applied</div><div class="val" id="m-total">0</div></div>
      <div class="metric"><div class="label">Companies</div><div class="val" id="m-companies">0</div></div>
      <div class="metric"><div class="label">Dry-Run Drafts</div><div class="val" id="m-dry">0</div></div>
      <div class="metric"><div class="label">Manual Review</div><div class="val" id="m-manual">0</div></div>
    </section>

    <div class="grid">
      <div>
        <div class="card">
          <h2>LLM Provider &amp; API Key</h2>
          <div class="hint">
            <strong>Using Google AI Pro?</strong> Sign in to <a href="https://aistudio.google.com" target="_blank" rel="noreferrer">Google AI Studio</a> with your Pro Google account, claim free API credits / create a Gemini API key, and paste it below (defaults to <code>gemini-3.5-flash-lite</code>).
          </div>
          <div class="field">
            <label for="llm-provider">Provider</label>
            <select id="llm-provider" onchange="onProviderChange()">
              <option value="gemini">Google Gemini 3.x / 4.x (AI Studio)</option>
              <option value="openrouter">OpenRouter</option>
              <option value="ollama">Local Ollama (CPU)</option>
            </select>
          </div>
          <div class="field" id="gemini-preset-group">
            <label for="gemini-model-select">Gemini Model Preset</label>
            <select id="gemini-model-select" onchange="onGeminiPresetChange()">
              <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite (Default · Minimal Reasoning)</option>
              <option value="gemini-3.8-flash">gemini-3.8-flash (Low Reasoning)</option>
              <option value="gemini-4-hydrogen">gemini-4-hydrogen (Low Reasoning)</option>
            </select>
          </div>
          <div class="field">
            <label for="llm-model">Model</label>
            <input id="llm-model" type="text" placeholder="gemini-3.5-flash-lite" />
          </div>
          <div class="field" id="api-key-group">
            <label for="llm-key">API Key <span id="key-saved-badge" style="color:#34d399;"></span></label>
            <input id="llm-key" type="password" placeholder="Paste GEMINI_API_KEY or OPENROUTER_API_KEY" />
          </div>
          <div class="btn-row">
            <button onclick="saveLLMConfig()">Save Config (.env)</button>
            <button class="btn-primary" onclick="testLLM()">Test Connection</button>
          </div>
          <div id="llm-test-status" class="msg-status"></div>
        </div>

        <div class="card">
          <h2>Wellfound Automation Controls</h2>
          <div class="field">
            <label for="search-url">Target Search Page</label>
            <select id="search-url" onchange="syncCustomUrl()">
              <option value="https://wellfound.com/jobs">Wellfound Feed (wellfound.com/jobs)</option>
              <option value="https://wellfound.com/role/l/machine-learning-engineer/india">ML Engineer · India</option>
              <option value="https://wellfound.com/role/l/artificial-intelligence-engineer/india">AI Engineer · India</option>
              <option value="https://wellfound.com/role/l/data-scientist/india">Data Scientist · India</option>
              <option value="__custom__">Custom URL...</option>
            </select>
          </div>
          <div class="field" id="custom-url-wrap" style="display:none;">
            <label for="custom-url">Custom Wellfound URL</label>
            <input id="custom-url" type="text" placeholder="https://wellfound.com/jobs?..." />
          </div>
          <div class="row">
            <div class="field">
              <label for="daily-cap">Daily Cap</label>
              <input id="daily-cap" type="number" min="1" max="100" value="25" />
            </div>
            <div class="field">
              <label for="max-pages">Max Pages</label>
              <input id="max-pages" type="number" min="1" max="10" value="2" />
            </div>
          </div>
          <label class="check-row"><input id="chk-filter" type="checkbox" checked /> AI/ML/GenAI keyword filter only</label>
          <label class="check-row"><input id="chk-fallback" type="checkbox" /> Allow static resume fallback if LLM unavailable</label>
          <div class="btn-row">
            <button onclick="startAgent('login')">1. Open Login</button>
            <button class="btn-primary" onclick="startAgent('dry_run')">2. Run Dry-Run</button>
            <button class="btn-green" onclick="startAgent('run')">3. Run Live Apply</button>
          </div>
          <div id="run-status" class="msg-status"></div>
        </div>
      </div>

      <div>
        <div class="card">
          <div class="tabs">
            <button class="tab-btn active" onclick="switchTab('live', this)">Live Activity &amp; Drafts</button>
            <button class="tab-btn" onclick="switchTab('applied', this)">Applied / Drafts DB</button>
            <button class="tab-btn" onclick="switchTab('manual', this)">Manual Review</button>
            <button class="tab-btn" onclick="switchTab('resume', this)">Resume Modules</button>
          </div>

          <div id="tab-live" class="tab-pane active">
            <div id="live-log" class="log-box">Ready. Click "Test Connection", then "Run Dry-Run" to preview cover notes.</div>
            <h2 style="margin-top:16px;">Latest Session Drafts</h2>
            <div id="session-drafts"></div>
          </div>

          <div id="tab-applied" class="tab-pane">
            <div id="applied-list"></div>
          </div>

          <div id="tab-manual" class="tab-pane">
            <div id="manual-list"></div>
          </div>

          <div id="tab-resume" class="tab-pane">
            <div id="resume-box"></div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <script>
    const DEFAULT_MODELS = {
      gemini: 'gemini-3.5-flash-lite',
      openrouter: 'anthropic/claude-3.5-haiku',
      ollama: 'llama3:8b'
    };
    const GEMINI_PRESETS = ['gemini-3.5-flash-lite', 'gemini-3.8-flash', 'gemini-4-hydrogen'];
    let activeTab = 'live';
    let configInitialized = false;
    let providerKeyStatus = { gemini: false, openrouter: false, ollama: true };

    function esc(s) {
      return String(s ?? '').replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
      }[c]));
    }

    function switchTab(id, btn) {
      activeTab = id;
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
      btn.classList.add('active');
      document.getElementById('tab-' + id).classList.add('active');
    }

    function updateKeyBadge() {
      const p = document.getElementById('llm-provider').value;
      const badge = document.getElementById('key-saved-badge');
      if (p === 'ollama') {
        badge.textContent = '';
        return;
      }
      const hasKey = Boolean(providerKeyStatus[p]);
      badge.textContent = hasKey ? '(key configured)' : '(no key set)';
      badge.style.color = hasKey ? '#34d399' : '#fbbf24';
    }

    function onGeminiPresetChange() {
      const sel = document.getElementById('gemini-model-select').value;
      document.getElementById('llm-model').value = sel;
    }

    function onProviderChange() {
      const p = document.getElementById('llm-provider').value;
      const m = document.getElementById('llm-model');
      if (!m.value || Object.values(DEFAULT_MODELS).includes(m.value) || GEMINI_PRESETS.includes(m.value)) {
        m.value = DEFAULT_MODELS[p] || '';
      }
      document.getElementById('gemini-preset-group').style.display = (p === 'gemini') ? 'block' : 'none';
      if (p === 'gemini' && GEMINI_PRESETS.includes(m.value)) {
        document.getElementById('gemini-model-select').value = m.value;
      }
      document.getElementById('api-key-group').style.display = (p === 'ollama') ? 'none' : 'block';
      updateKeyBadge();
    }

    function syncCustomUrl() {
      const val = document.getElementById('search-url').value;
      document.getElementById('custom-url-wrap').style.display = (val === '__custom__') ? 'block' : 'none';
    }

    async function saveLLMConfig() {
      const provider = document.getElementById('llm-provider').value;
      const model = document.getElementById('llm-model').value.trim();
      const api_key = document.getElementById('llm-key').value.trim();
      const statusEl = document.getElementById('llm-test-status');
      statusEl.textContent = 'Saving configuration...';
      statusEl.className = 'msg-status';
      const res = await fetch('/api/config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ provider, model, api_key })
      });
      const data = await res.json();
      if (data.ok) {
        statusEl.textContent = 'Saved to .env (' + data.provider + '/' + data.model + ')';
        statusEl.className = 'msg-status ok';
        document.getElementById('llm-key').value = '';
        await refreshState();
      } else {
        statusEl.textContent = data.error || 'Failed to save config';
        statusEl.className = 'msg-status err';
      }
    }

    async function testLLM() {
      const provider = document.getElementById('llm-provider').value;
      const model = document.getElementById('llm-model').value.trim();
      const api_key = document.getElementById('llm-key').value.trim();
      const statusEl = document.getElementById('llm-test-status');
      statusEl.textContent = 'Testing connection...';
      statusEl.className = 'msg-status';
      const res = await fetch('/api/test-llm', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ provider, model, api_key })
      });
      const data = await res.json();
      statusEl.textContent = data.message || (data.ok ? 'Connected' : 'Connection failed');
      statusEl.className = 'msg-status ' + (data.ok ? 'ok' : 'err');
    }

    async function startAgent(mode) {
      const sel = document.getElementById('search-url').value;
      const url = sel === '__custom__' ? document.getElementById('custom-url').value.trim() : sel;
      const payload = {
        mode,
        provider: document.getElementById('llm-provider').value,
        model: document.getElementById('llm-model').value.trim(),
        api_key: document.getElementById('llm-key').value.trim(),
        search_urls: url ? [url] : [],
        daily_cap: parseInt(document.getElementById('daily-cap').value || '25', 10),
        max_pages: parseInt(document.getElementById('max-pages').value || '2', 10),
        filter_relevant_only: document.getElementById('chk-filter').checked,
        allow_fallback: document.getElementById('chk-fallback').checked,
      };
      const el = document.getElementById('run-status');
      const res = await fetch('/api/start', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      el.textContent = data.message || (data.ok ? 'Started' : data.error);
      el.className = 'msg-status ' + (data.ok ? 'ok' : 'err');
      await refreshState();
    }

    async function stopAgent() {
      await fetch('/api/stop', { method: 'POST' });
      await refreshState();
    }

    async function retryManual(jobUrl) {
      await fetch('/api/manual-review/delete', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ job_url: jobUrl })
      });
      await refreshState();
    }

    async function clearManualCategory(category) {
      await fetch('/api/manual-review/clear-category', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ category })
      });
      await refreshState();
    }

    function renderDraftCard(d) {
      const qaHtml = Object.entries(d.screening_answers || {}).map(([q, a]) =>
        `<div class="qa-pair"><strong>Q:</strong> ${esc(q)}<div class="pitch-pre">${esc(a)}</div></div>`
      ).join('');
      const badge = d.submit_ready
        ? '<span class="badge badge-applied">Submit Ready</span>'
        : `<span class="badge badge-blocked">${esc(d.blocking_reason || 'Blocked')}</span>`;
      return `
        <div class="item-card">
          <div class="item-head">
            <div>
              <div class="item-title">${esc(d.role_title)} · ${esc(d.company_name)}</div>
              <div style="font-size:0.78rem; color:var(--muted);">
                <a href="${esc(d.job_url)}" target="_blank" rel="noreferrer">${esc(d.job_url)}</a>
                ${d.hiring_contact_name ? ' · Contact: ' + esc(d.hiring_contact_name) : ''}
              </div>
            </div>
            ${badge}
          </div>
          ${d.cover_note ? `<div class="pitch-pre">${esc(d.cover_note)}</div>` : ''}
          ${qaHtml}
        </div>
      `;
    }

    async function refreshState() {
      try {
        const res = await fetch('/api/state');
        const data = await res.json();

        document.getElementById('m-today').textContent = `${data.stats.applied_today} / ${data.daily_cap}`;
        document.getElementById('m-total').textContent = data.stats.applied_total;
        document.getElementById('m-companies').textContent = data.stats.companies_applied;
        document.getElementById('m-dry').textContent = data.stats.dry_run_total;
        document.getElementById('m-manual').textContent = data.stats.manual_review_total;

        const running = data.running;
        document.getElementById('status-text').textContent = data.status_label;
        const dot = document.getElementById('status-dot');
        dot.className = 'dot' + (running ? (data.stopping ? ' stopping' : ' running') : '');
        document.getElementById('btn-stop').disabled = !running;
        document.getElementById('active-llm').textContent = `${data.llm.provider} / ${data.llm.model}`;

        providerKeyStatus = {
          gemini: Boolean(data.llm.has_gemini_key),
          openrouter: Boolean(data.llm.has_openrouter_key),
          ollama: true
        };
        if (!configInitialized) {
          document.getElementById('llm-provider').value = data.llm.provider;
          document.getElementById('llm-model').value = data.llm.model;
          onProviderChange();
          configInitialized = true;
        } else {
          updateKeyBadge();
        }

        const logBox = document.getElementById('live-log');
        const wasNearBottom = logBox.scrollTop + logBox.clientHeight >= logBox.scrollHeight - 40;
        logBox.textContent = (data.logs && data.logs.length) ? data.logs.join('\\n') : 'No activity yet.';
        if (wasNearBottom) logBox.scrollTop = logBox.scrollHeight;

        const draftsEl = document.getElementById('session-drafts');
        draftsEl.innerHTML = (data.session_drafts && data.session_drafts.length)
          ? data.session_drafts.map(renderDraftCard).join('')
          : '<p style="color:var(--muted); font-size:0.85rem;">No drafts captured in this session yet.</p>';

        const appliedEl = document.getElementById('applied-list');
        appliedEl.innerHTML = (data.applied_jobs && data.applied_jobs.length)
          ? data.applied_jobs.map(item => {
              const qa = Object.entries(item.screening_answers || {}).map(([q, a]) =>
                `<div class="qa-pair"><strong>Q:</strong> ${esc(q)}<div class="pitch-pre">${esc(a)}</div></div>`
              ).join('');
              const cls = item.status === 'applied' ? 'badge-applied' : 'badge-dry_run';
              return `
                <div class="item-card">
                  <div class="item-head">
                    <div>
                      <div class="item-title">${esc(item.role)} · ${esc(item.company)}</div>
                      <div style="font-size:0.78rem; color:var(--muted);">
                        <a href="${esc(item.job_url)}" target="_blank" rel="noreferrer">${esc(item.job_url)}</a> · ${esc(item.applied_at)}
                      </div>
                    </div>
                    <span class="badge ${cls}">${esc(item.status)}</span>
                  </div>
                  ${item.pitch_used ? `<div class="pitch-pre">${esc(item.pitch_used)}</div>` : ''}
                  ${qa}
                </div>`;
            }).join('')
          : '<p style="color:var(--muted); font-size:0.85rem;">No applied or dry-run jobs recorded yet.</p>';

        const manualEl = document.getElementById('manual-list');
        const summary = data.manual_review_summary || {};
        const summaryEntries = Object.entries(summary);
        const summaryBar = summaryEntries.length
          ? `<div class="item-card" style="margin-bottom:12px;">
               <div style="font-size:0.8rem; color:var(--muted); margin-bottom:8px;">Grouped by Reason (click to selectively re-queue):</div>
               <div style="display:flex; flex-wrap:wrap; gap:8px;">
                 ${summaryEntries.map(([cat, cnt]) =>
                   `<button class="btn-sm" onclick="clearManualCategory('${esc(cat)}')">Re-queue ${esc(cat)} (${cnt})</button>`
                 ).join('')}
               </div>
             </div>`
          : '';
        manualEl.innerHTML = (data.manual_review && data.manual_review.length)
          ? summaryBar + data.manual_review.map(item => `
              <div class="item-card">
                <div class="item-head">
                  <div>
                    <div class="item-title">${esc(item.role)} · ${esc(item.company)}</div>
                    <div style="font-size:0.78rem; color:var(--muted);">
                      <a href="${esc(item.job_url)}" target="_blank" rel="noreferrer">${esc(item.job_url)}</a> · ${esc(item.logged_at)}
                    </div>
                  </div>
                  <div style="display:flex; align-items:center; gap:6px;">
                    <span class="badge badge-blocked">${esc(item.category || 'other')}</span>
                    <button class="btn-sm" onclick="retryManual('${esc(item.job_url)}')">Re-queue</button>
                  </div>
                </div>
                <div style="margin-top:8px; font-size:0.83rem; color:#fbbf24;">Reason: ${esc(item.reason)}</div>
              </div>`).join('')
          : '<p style="color:var(--muted); font-size:0.85rem;">Manual review queue is empty.</p>';

        const resEl = document.getElementById('resume-box');
        if (!resEl.innerHTML) {
          resEl.innerHTML = `
            <div class="item-card">
              <div class="item-title">${esc(data.profile.name)} · ${esc(data.profile.email)}</div>
              <p style="font-size:0.84rem; color:var(--muted); margin:6px 0;">${esc(data.profile.summary)}</p>
              <div style="font-size:0.8rem;">
                <a href="${esc(data.profile.portfolio_url)}" target="_blank" rel="noreferrer">Portfolio</a> ·
                <a href="${esc(data.profile.github_url)}" target="_blank" rel="noreferrer">GitHub</a> ·
                <a href="${esc(data.profile.linkedin_url)}" target="_blank" rel="noreferrer">LinkedIn</a>
              </div>
            </div>
          ` + data.modules.map(m => `
            <div class="item-card">
              <div class="item-title">${esc(m.role)} · ${esc(m.organization)} <span style="color:var(--muted); font-weight:400;">(${esc(m.duration)})</span></div>
              <div style="font-size:0.76rem; color:var(--blue); margin:4px 0;">Tags: ${esc((m.domain_tags || []).join(', '))}</div>
              <div style="font-size:0.83rem; color:var(--text);">${esc(m.summary)}</div>
            </div>
          `).join('');
        }
      } catch (err) {
        console.error(err);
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

            mode = str(payload.get("mode", "dry_run"))
            if mode not in ("login", "dry_run", "run"):
                return {"ok": False, "error": f"Invalid mode: {mode}"}

            provider = str(payload.get("provider") or LLMConfig().provider)
            model = str(payload.get("model") or "")
            api_key = str(payload.get("api_key") or "")
            if api_key:
                self.save_llm_config(provider, model, api_key)

            daily_cap = int(payload.get("daily_cap") or DAILY_APPLICATION_CAP)
            max_pages = int(payload.get("max_pages") or 2)
            search_urls = payload.get("search_urls") or WELLFOUND_SEARCH_URLS
            filter_relevant_only = bool(payload.get("filter_relevant_only", True))
            allow_fallback = bool(payload.get("allow_fallback", False))

            self._daily_cap = daily_cap
            self._stop_event.clear()
            self._session_drafts = []
            self._mode_label = {
                "login": "Login Browser Open",
                "dry_run": "Running Dry-Run",
                "run": "Running Live Apply",
            }[mode]

            llm_cfg = LLMConfig(provider=provider, model=model, api_key=api_key)
            pg = PitchGenerator(llm_config=llm_cfg, allow_fallback=allow_fallback)
            agent = WellfoundAgent(
                db=self.db,
                pitch_generator=pg,
                daily_cap=daily_cap,
                search_urls=search_urls,
                max_pages_per_url=max_pages,
                filter_relevant_only=filter_relevant_only,
                on_dry_run_draft=self._on_draft,
                on_event=self.log,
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
            "llm": {
                "provider": cfg.provider,
                "model": cfg.model,
                "has_key": bool(cfg.api_key),
                "has_gemini_key": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
                "has_openrouter_key": bool(os.getenv("OPENROUTER_API_KEY")),
            },
            "stats": self.db.get_stats(),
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
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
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
