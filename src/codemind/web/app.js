const $ = id => document.getElementById(id);
const api = '/api/v1';

let activeWorkspace = 'repo';
let activeTab = 'explore';
let cachedXray = null;

function isDark() {
  return document.documentElement.getAttribute('data-theme') !== 'light';
}

function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  localStorage.setItem('codemind-theme', theme);
  $('themeToggle').textContent = theme === 'dark' ? 'Light mode' : 'Dark mode';
  if (graphState.data) renderGraphExplorer(false);
}

async function request(url, options) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

function setStatus(message) {
  $('status').textContent = message;
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function switchWorkspace(ws) {
  activeWorkspace = ws;
  document.querySelectorAll('.ws-tab').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.ws === ws);
  });
  $('workspaceRepo').hidden = ws !== 'repo';
  $('workspaceGithub').hidden = ws !== 'github';
  $('workspaceEngineering').hidden = ws !== 'engineering';
  $('workspaceInvestigations').hidden = ws !== 'investigations';
  $('workspaceSecurity').hidden = ws !== 'security';
  $('workspacePlatform').hidden = ws !== 'platform';

  if (ws === 'github') renderGithubShell();
  else if (ws === 'engineering') renderEngineeringShell();
  else if (ws === 'investigations') renderInvestigationsWorkspace();
  else if (ws === 'security') renderSecurityShell();
  else if (ws === 'platform') loadPlatformOperations();
}

function switchTab(tab) {
  if (activeWorkspace !== 'repo') switchWorkspace('repo');
  activeTab = tab;
  document.querySelectorAll('.mode-tab').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.tab === tab);
  });
  $('paneExplore').hidden = tab !== 'explore';
  $('paneGraph').hidden = tab !== 'graph';
  $('paneFeature').hidden = !['traces', 'diff', 'xray'].includes(tab);
  if (tab !== 'graph' && graphState.expanded) {
    graphState.expanded = false;
    $('graphExplorer').classList.remove('is-expanded');
  }
}

async function loadRepositories(selectId) {
  const repos = await request(`${api}/repositories`);
  const select = $('repository');
  select.replaceChildren();
  if (!repos.length) {
    select.add(new Option('No repositories yet', ''));
    $('repoPulse').hidden = true;
    $('repoSnapshot').hidden = true;
    setStatus('Add a repository to start exploring.');
    return;
  }
  const counts = repos.reduce((acc, r) => ((acc[r.name] = (acc[r.name] || 0) + 1), acc), {});
  repos.forEach(repo => {
    const label = counts[repo.name] > 1 ? `${repo.name} (${repo.id.slice(0, 6)})` : repo.name;
    select.add(new Option(label, repo.id));
  });
  if (selectId) select.value = selectId;
  setStatus(`${repos.length} repositor${repos.length === 1 ? 'y' : 'ies'} ready`);
  await loadOverviewSnapshot();
  if (activeWorkspace === 'platform') await loadPlatformOperations();
  else if (activeWorkspace === 'engineering') renderEngineeringShell();
}

async function loadOverviewSnapshot() {
  const repo = $('repository').value;
  const pulse = $('repoPulse');
  const snap = $('repoSnapshot');
  cachedXray = null;
  if (!repo) {
    pulse.hidden = true;
    snap.hidden = true;
    return;
  }
  try {
    const [xray, traces] = await Promise.all([
      request(`${api}/repositories/${repo}/xray`),
      request(`${api}/repositories/${repo}/traces`),
    ]);
    cachedXray = xray;
    const ov = xray.overview;
    const langs = xray.languages.map(l => l.language).join(', ');
    pulse.hidden = false;
    pulse.textContent = `${xray.commit_hash.slice(0, 7)} · ${ov.files} files · ${ov.symbols} symbols · ${ov.resolved_calls} resolved calls${langs ? ` · ${langs}` : ''}`;

    const hubsHtml = (xray.hubs || []).slice(0, 6).map(h => `
      <div class="bento-item">
        <div class="bento-item-info">
          <strong>${escapeHtml(h.name)}</strong>
          <span class="tag is-info is-light ml-1">${h.fan_in} callers</span>
          <div class="muted">${escapeHtml(h.path)}:${h.start_line} · ${h.fan_out} callees</div>
        </div>
        <div class="bento-item-actions">
          <button type="button" class="button is-small is-light snap-ask-btn" data-name="${escapeHtml(h.name)}">Callers</button>
          <button type="button" class="button is-small is-primary snap-graph-btn" data-symbol="${escapeHtml(h.symbol_id)}">Graph</button>
        </div>
      </div>
    `).join('') || '<div class="muted is-size-7">No cross/same-file hubs indexed yet.</div>';

    const routesHtml = (traces.routes || []).slice(0, 6).map(r => `
      <div class="bento-item">
        <div class="bento-item-info">
          <span class="tag is-primary is-light mr-1">${escapeHtml(r.method)}</span>
          <strong style="font-family:ui-monospace,SFMono-Regular,Consolas,monospace;">${escapeHtml(r.route)}</strong>
          <div class="muted">${escapeHtml(r.handler.name)} · ${r.callees.length} callee(s) · ${r.tests.length} test(s)</div>
        </div>
        <div class="bento-item-actions">
          <button type="button" class="button is-small is-light snap-file-btn" data-path="${escapeHtml(r.handler.path)}" data-start="${r.handler.start_line}" data-end="${r.handler.end_line}" data-commit="${escapeHtml(traces.commit_hash)}">File</button>
          <button type="button" class="button is-small is-primary snap-graph-btn" data-symbol="${escapeHtml(r.handler.symbol_id)}">Graph</button>
        </div>
      </div>
    `).join('') || (xray.hotspots || []).slice(0, 6).map(h => `
      <div class="bento-item">
        <div class="bento-item-info">
          <strong>${escapeHtml(h.name)}</strong>
          <span class="tag is-warning is-light ml-1">${h.line_count}L</span>
          <div class="muted">${escapeHtml(h.path)}:${h.start_line} · ${h.fan_out} callees</div>
        </div>
        <div class="bento-item-actions">
          <button type="button" class="button is-small is-light snap-file-btn" data-path="${escapeHtml(h.path)}" data-start="${h.start_line}" data-end="${h.end_line}" data-commit="${escapeHtml(xray.commit_hash)}">File</button>
          <button type="button" class="button is-small is-primary snap-graph-btn" data-symbol="${escapeHtml(h.symbol_id)}">Graph</button>
        </div>
      </div>
    `).join('') || '<div class="muted is-size-7">No routes or hotspots detected.</div>';

    const hasSearchOrInv = !$('investigation').hidden || $('results').children.length > 0;
    snap.hidden = hasSearchOrInv;
    snap.innerHTML = `
      <div class="bento-grid">
        <div class="bento-card">
          <div class="bento-head">
            <h3>Top Architectural Hubs</h3>
            <button type="button" class="button is-small is-light" id="snapToXray">Full X-Ray →</button>
          </div>
          <div class="bento-list">${hubsHtml}</div>
        </div>
        <div class="bento-card">
          <div class="bento-head">
            <h3>${(traces.routes || []).length ? 'API Entrypoint Routes' : 'Complexity Hotspots'}</h3>
            <button type="button" class="button is-small is-light" id="snapToTraces">${(traces.routes || []).length ? 'All traces →' : 'X-Ray →'}</button>
          </div>
          <div class="bento-list">${routesHtml}</div>
        </div>
      </div>
    `;
    $('snapToXray').addEventListener('click', () => loadXray());
    $('snapToTraces').addEventListener('click', () => (traces.routes || []).length ? loadRouteTraces() : loadXray());
    snap.querySelectorAll('.snap-graph-btn').forEach(el => el.addEventListener('click', () => openGraphExplorer(repo, el.dataset.symbol, el)));
    snap.querySelectorAll('.snap-ask-btn').forEach(el => el.addEventListener('click', () => { $('query').value = `Who calls ${el.dataset.name}?`; investigate(); }));
    snap.querySelectorAll('.snap-file-btn').forEach(el => el.addEventListener('click', () => openFileDrawer(repo, el.dataset.path, el.dataset.commit, Number(el.dataset.start), Number(el.dataset.end))));
  } catch {
    pulse.hidden = true;
    snap.hidden = false;
    snap.innerHTML = '<div class="empty-state">No indexed commits yet for this repository. Use <strong>Time Machine</strong> or <strong>+ Add repository</strong> to index a commit.</div>';
  }
}

function closeFileDrawer() {
  $('fileDrawer').hidden = true;
  $('fileBackdrop').hidden = true;
}

async function openFileDrawer(repo, path, commitHash = null, startLine = null, endLine = null) {
  if (!repo || !path) return;
  setStatus(`Loading ${path}…`);
  try {
    const params = new URLSearchParams({ path });
    if (commitHash) params.set('commit', commitHash);
    const file = await request(`${api}/repositories/${repo}/file?${params.toString()}`);
    $('fileDrawerMeta').innerHTML = `<span class="tag is-link is-light">${escapeHtml(file.language)}</span><span>commit ${escapeHtml((file.commit_hash || '').slice(0, 12))}</span>${startLine ? `<span>lines ${startLine}–${endLine || startLine}</span>` : ''}`;
    $('fileDrawerPath').textContent = file.path;
    const lines = file.content.split(/\r?\n/);
    $('fileDrawerBody').innerHTML = lines.map((text, idx) => {
      const ln = idx + 1;
      const hi = startLine && ln >= startLine && ln <= (endLine || startLine);
      return `<div class="file-line${hi ? ' is-highlighted' : ''}" data-line="${ln}"><span class="file-ln">${ln}</span><span class="file-code">${escapeHtml(text || ' ')}</span></div>`;
    }).join('');
    $('fileBackdrop').hidden = false;
    $('fileDrawer').hidden = false;
    const targetEl = $('fileDrawerBody').querySelector('.file-line.is-highlighted');
    if (targetEl) targetEl.scrollIntoView({ block: 'center' });
    setStatus(`Viewing ${file.path} at commit ${(file.commit_hash || '').slice(0, 12)}.`);
  } catch (error) { setStatus(error.message); }
}

function openAddRepoModal() { $('addRepoBackdrop').hidden = false; $('addRepoModal').hidden = false; $('repoName').focus(); }
function closeAddRepoModal() { $('addRepoBackdrop').hidden = true; $('addRepoModal').hidden = true; }

async function search() {
  const repo = $('repository').value, q = $('query').value.trim();
  if (!repo || q.length < 2) { setStatus('Choose a repository and enter at least two characters.'); return; }
  switchTab('explore');
  $('search').disabled = true; $('results').replaceChildren(); $('investigation').hidden = true; $('repoSnapshot').hidden = true;
  setStatus('Searching indexed source…');
  try {
    const data = await request(`${api}/repositories/${repo}/search?q=${encodeURIComponent(q)}`);
    const channels = Object.entries(data.channels || {}).map(([name, state]) => `${name.replaceAll('_', ' ')}: ${state}`).join(' · ');
    setStatus(`${data.results.length} evidence result${data.results.length === 1 ? '' : 's'} for “${q}”${channels ? ` · ${channels}` : ''}`);
    if (!data.results.length) {
      $('results').innerHTML = '<div class="empty-state">No matching indexed source found. Try a symbol name or return to the overview. <div class="mt-3"><button type="button" class="button is-small is-light" id="backOverview">Back to overview</button></div></div>';
      $('backOverview').addEventListener('click', () => { $('results').replaceChildren(); $('repoSnapshot').hidden = false; });
      return;
    }
    const grid = document.createElement('div');
    grid.className = 'results-grid';
    data.results.forEach(hit => {
      const card = document.createElement('article');
      card.className = 'result-card';
      card.innerHTML = `<div class="meta"><span class="tag is-link is-light">${escapeHtml(hit.kind)}</span><span>${escapeHtml(hit.path)}:${hit.start_line}–${hit.end_line}</span><span>commit ${escapeHtml(hit.commit_hash.slice(0, 12))}</span></div><h2 class="title is-6 result-title">${escapeHtml(hit.name || hit.path)}</h2><pre class="code-snippet">${escapeHtml(hit.source)}</pre><div class="buttons are-small result-actions">${hit.symbol_id ? `<button class="button is-light callers" data-symbol="${escapeHtml(hit.symbol_id)}">Show callers</button><button class="button is-light graph-button" data-symbol="${escapeHtml(hit.symbol_id)}">Explore relationships</button>` : ''}<button class="button is-light view-file-button">View full file</button></div>${hit.symbol_id ? '<div class="caller" hidden></div>' : ''}`;
      card.querySelector('.view-file-button').addEventListener('click', () => openFileDrawer(repo, hit.path, hit.commit_hash, hit.start_line, hit.end_line));
      if (hit.symbol_id) {
        const button = card.querySelector('.callers'), callers = card.querySelector('.caller');
        button.addEventListener('click', async () => {
          button.disabled = true;
          try {
            const rows = await request(`${api}/repositories/${repo}/symbols/${hit.symbol_id}/callers`);
            callers.hidden = false;
            callers.innerHTML = rows.length ? rows.map(row => `<div>${escapeHtml(row.name)} — ${escapeHtml(row.path)}:${row.call_start_line} <span class="muted">(${escapeHtml(row.confidence)}; ${escapeHtml(row.evidence)})</span></div>`).join('') : 'No indexed callers found.';
          } catch (error) { callers.hidden = false; callers.textContent = error.message; }
          finally { button.disabled = false; }
        });
        card.querySelector('.graph-button').addEventListener('click', e => openGraphExplorer(repo, hit.symbol_id, e.currentTarget));
      }
      grid.append(card);
    });
    $('results').append(grid);
  } catch (error) { setStatus(error.message); }
  finally { $('search').disabled = false; }
}

async function runInvestigationQuery(repo, question, intent, targetPanel, triggerBtn) {
  triggerBtn.disabled = true;
  targetPanel.hidden = true;
  setStatus('Investigating the latest indexed commit…');
  try {
    const result = await request(`${api}/repositories/${repo}/investigations`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, intent, max_evidence: 8 }),
    });
    targetPanel.hidden = false;
    const findings = result.findings.map((finding, idx) => `<article class="citation-card"><div class="meta"><span class="tag is-info is-light">${escapeHtml(finding.kind)}</span><span>${escapeHtml(finding.path)}:${finding.start_line}–${finding.end_line}</span><span>commit ${escapeHtml(finding.commit_hash.slice(0, 12))}</span><span>${escapeHtml(finding.confidence)}</span></div><h2 class="title is-6 result-title">${escapeHtml(finding.title)}</h2><pre class="code-snippet">${escapeHtml(finding.source)}</pre><div class="buttons are-small result-actions"><button type="button" class="button is-light citation-file-btn" data-idx="${idx}">View full file</button></div></article>`).join('');
    const limitations = result.limitations.map(item => `<li>${escapeHtml(item)}</li>`).join('');
    targetPanel.innerHTML = `<div class="feature-header mb-1"><div class="meta"><span class="tag is-primary is-light">${escapeHtml(result.intent)}</span><span class="tag is-light">Evidence summary</span><span>commit ${escapeHtml(result.commit_hash.slice(0, 12))}</span></div>${targetPanel.id === 'investigation' ? '<button type="button" class="button is-small is-light" id="clearInvestigation">Back to overview</button>' : ''}</div><p class="answer">${escapeHtml(result.answer)}</p><div class="citation-grid">${findings || '<p class="muted">No citations found.</p>'}</div><details><summary>Scope and limitations</summary><ul>${limitations}</ul></details>`;
    if ($('clearInvestigation')) $('clearInvestigation').addEventListener('click', () => { targetPanel.hidden = true; $('repoSnapshot').hidden = false; });
    targetPanel.querySelectorAll('.citation-file-btn').forEach(btn => {
      const finding = result.findings[Number(btn.dataset.idx)];
      if (finding) btn.addEventListener('click', () => openFileDrawer(repo, finding.path, finding.commit_hash, finding.start_line, finding.end_line));
    });
    setStatus('Investigation complete. Findings are scoped to the displayed commit.');
  } catch (error) {
    targetPanel.hidden = false;
    targetPanel.textContent = error.message;
    setStatus('Investigation could not be completed.');
  } finally {
    triggerBtn.disabled = false;
  }
}

async function investigate() {
  const repo = $('repository').value, question = $('query').value.trim();
  if (!repo || question.length < 3) { setStatus('Choose a repository and enter a question of at least three characters.'); return; }
  switchTab('explore');
  $('results').replaceChildren();
  $('repoSnapshot').hidden = true;
  await runInvestigationQuery(repo, question, 'auto', $('investigation'), $('ask'));
}

const graphState = {
  repo: null, rootId: null, depth: 2, data: null, mode: 'blast',
  edgeKind: 'ALL', showUnresolved: false, expanded: false,
  selectedNodeId: null, selectedEdgeId: null,
  positions: {}, view: { x: 0, y: 0, k: 1 },
};

function shortLabel(name, max = 24) {
  const value = String(name || '');
  if (value.length <= max) return value;
  const tail = value.split('.').slice(-2).join('.');
  return tail.length <= max ? tail : `${tail.slice(0, max - 1)}…`;
}

function buildVisibleGraph() {
  const data = graphState.data;
  if (!data) return { nodes: [], edges: [], nodeById: {} };
  const nodes = data.nodes.map(n => ({ ...n, virtual: false }));
  const nodeById = Object.fromEntries(nodes.map(n => [n.id, n]));
  const edges = [];
  let ghostCount = 0;
  const ghostKeys = {};

  for (const edge of data.edges) {
    if (graphState.edgeKind !== 'ALL' && edge.kind !== graphState.edgeKind) continue;
    if (edge.target_symbol_id && nodeById[edge.source_symbol_id] && nodeById[edge.target_symbol_id]) {
      edges.push(edge);
    } else if (!edge.target_symbol_id && graphState.showUnresolved && nodeById[edge.source_symbol_id]) {
      const ev = (edge.evidence || 'unresolved').trim().slice(0, 36);
      const gKey = `${edge.kind}:${ev}`;
      let ghostId = ghostKeys[gKey];
      if (!ghostId) {
        if (ghostCount >= 24) continue;
        ghostId = `ghost:${ghostCount++}`;
        ghostKeys[gKey] = ghostId;
        const ghost = {
          id: ghostId, name: ev || 'unresolved', kind: 'unresolved',
          path: edge.path, language: 'external', start_line: edge.start_line,
          end_line: edge.end_line, source: edge.evidence || '', virtual: true,
        };
        nodes.push(ghost);
        nodeById[ghostId] = ghost;
      }
      edges.push({ ...edge, target_symbol_id: ghostId });
    }
  }
  return { nodes, edges, nodeById };
}

function computeBlastMetrics(focusId, nodes, edges) {
  const incoming = new Map(), outgoing = new Map();
  for (const n of nodes) { incoming.set(n.id, []); outgoing.set(n.id, []); }
  for (const e of edges) {
    if (incoming.has(e.target_symbol_id)) incoming.get(e.target_symbol_id).push(e.source_symbol_id);
    if (outgoing.has(e.source_symbol_id)) outgoing.get(e.source_symbol_id).push(e.target_symbol_id);
  }
  const bfs = (start, adj) => {
    const dist = new Map([[start, 0]]);
    const queue = [start];
    while (queue.length) {
      const cur = queue.shift(), d = dist.get(cur);
      for (const nxt of (adj.get(cur) || [])) {
        if (!dist.has(nxt)) { dist.set(nxt, d + 1); queue.push(nxt); }
      }
    }
    dist.delete(start);
    return dist;
  };
  const upstream = bfs(focusId, incoming);
  const downstream = bfs(focusId, outgoing);
  const directCallers = edges.filter(e => e.target_symbol_id === focusId && e.kind === 'CALLS').length;
  const impactedFiles = new Set([focusId, ...upstream.keys()].map(id => nodes.find(n => n.id === id)?.path).filter(Boolean));
  return { upstream, downstream, directCallers, impactedFiles };
}

function layoutGraph(rootId, nodes, edges, metrics) {
  const cols = new Map();
  for (const n of nodes) {
    let col = 1;
    if (n.id === rootId) col = 0;
    else if (metrics.upstream.has(n.id)) col = -metrics.upstream.get(n.id);
    else if (metrics.downstream.has(n.id)) col = metrics.downstream.get(n.id);
    if (!cols.has(col)) cols.set(col, []);
    cols.get(col).push(n);
  }
  const pos = {};
  const colW = 248, rowH = 74;
  for (const [col, list] of cols.entries()) {
    list.sort((a, b) => a.path.localeCompare(b.path) || a.start_line - b.start_line || a.name.localeCompare(b.name));
    const startY = -((list.length - 1) * rowH) / 2;
    list.forEach((n, idx) => { pos[n.id] = { x: col * colW, y: startY + idx * rowH }; });
  }
  graphState.positions = pos;
}

function nodeColors(node, focusId, metrics) {
  const dark = isDark();
  if (node.virtual) {
    return dark
      ? { fill: '#161f33', stroke: '#64748b', text: '#cbd5e1', dash: '4 3', sub: '#94a3b8' }
      : { fill: '#f8fafc', stroke: '#94a3b8', text: '#475569', dash: '4 3', sub: '#64748b' };
  }
  if (graphState.mode === 'kind') {
    const palette = dark ? {
      function: { fill: '#1e1b4b', stroke: '#818cf8', text: '#e0e7ff', sub: '#a5b4fc' },
      method: { fill: '#0c2947', stroke: '#38bdf8', text: '#e0f2fe', sub: '#7dd3fc' },
      class: { fill: '#3b0764', stroke: '#e879f9', text: '#fae8ff', sub: '#f0abfc' },
      module: { fill: '#1e293b', stroke: '#94a3b8', text: '#f1f5f9', sub: '#94a3b8' },
      interface: { fill: '#064e3b', stroke: '#34d399', text: '#d1fae5', sub: '#6ee7b7' },
    } : {
      function: { fill: '#eef2ff', stroke: '#5b54d6', text: '#1e1b4b', sub: '#64748b' },
      method: { fill: '#f0f9ff', stroke: '#0284c7', text: '#0c4a6e', sub: '#64748b' },
      class: { fill: '#fdf4ff', stroke: '#a21caf', text: '#4a044e', sub: '#64748b' },
      module: { fill: '#f1f5f9', stroke: '#64748b', text: '#1e293b', sub: '#64748b' },
      interface: { fill: '#ecfdf5', stroke: '#059669', text: '#064e3b', sub: '#64748b' },
    };
    return palette[node.kind] || (dark
      ? { fill: '#161f33', stroke: '#64748b', text: '#e8eef9', sub: '#94a3b8' }
      : { fill: '#ffffff', stroke: '#64748b', text: '#17213b', sub: '#64748b' });
  }
  if (node.id === focusId) return { fill: '#5b54d6', stroke: '#818cf8', text: '#ffffff', sub: '#e0e7ff' };
  const up = metrics.upstream.get(node.id);
  if (up === 1) {
    return dark
      ? { fill: '#3f1221', stroke: '#fb7185', text: '#ffe4e6', sub: '#fda4af' }
      : { fill: '#fff1f2', stroke: '#e11d48', text: '#881337', sub: '#be123c' };
  }
  if (up === 2) {
    return dark
      ? { fill: '#3d2508', stroke: '#fbbf24', text: '#fef3c7', sub: '#fcd34d' }
      : { fill: '#fffbeb', stroke: '#d97706', text: '#78350f', sub: '#b45309' };
  }
  if (up >= 3) {
    return dark
      ? { fill: '#332d0b', stroke: '#eab308', text: '#fef9c3', sub: '#fde047' }
      : { fill: '#fefce8', stroke: '#ca8a04', text: '#713f12', sub: '#a16207' };
  }
  const down = metrics.downstream.get(node.id);
  if (down >= 1) {
    return dark
      ? { fill: '#102447', stroke: '#60a5fa', text: '#dbeafe', sub: '#93c5fd' }
      : { fill: '#eff6ff', stroke: '#2563eb', text: '#1e3a8a', sub: '#1d4ed8' };
  }
  return dark
    ? { fill: '#161f33', stroke: '#475569', text: '#cbd5e1', sub: '#94a3b8' }
    : { fill: '#ffffff', stroke: '#cbd5e1', text: '#475569', sub: '#64748b' };
}

function edgePathD(p1, p2, sameNode) {
  const hw = 92, hh = 25;
  if (sameNode) return `M ${p1.x - 24} ${p1.y - hh} C ${p1.x - 36} ${p1.y - hh - 44}, ${p1.x + 36} ${p1.y - hh - 44}, ${p1.x + 24} ${p1.y - hh}`;
  if (p2.x > p1.x + 30) {
    const sx = p1.x + hw, sy = p1.y, tx = p2.x - hw, ty = p2.y;
    const dx = Math.max(40, (tx - sx) * 0.48);
    return `M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`;
  }
  const dir = p1.y <= p2.y ? -1 : 1;
  const sx = p1.x, sy = p1.y + dir * hh, tx = p2.x, ty = p2.y + dir * hh;
  const arch = Math.max(48, Math.abs(p1.x - p2.x) * 0.25);
  return `M ${sx} ${sy} C ${sx} ${sy + dir * arch}, ${tx} ${ty + dir * arch}, ${tx} ${ty}`;
}

function fitGraphView(nodes) {
  const svg = $('graphSvg');
  if (!svg || !nodes.length) return;
  const rect = svg.getBoundingClientRect();
  const w = rect.width || 880, h = rect.height || 520;
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  for (const n of nodes) {
    const p = graphState.positions[n.id];
    if (!p) continue;
    minX = Math.min(minX, p.x - 105); maxX = Math.max(maxX, p.x + 105);
    minY = Math.min(minY, p.y - 36); maxY = Math.max(maxY, p.y + 36);
  }
  const bw = Math.max(120, maxX - minX), bh = Math.max(100, maxY - minY);
  const k = Math.max(0.35, Math.min(1.15, Math.min((w - 48) / bw, (h - 56) / bh)));
  graphState.view = { k, x: w / 2 - ((minX + maxX) / 2) * k, y: h / 2 - ((minY + maxY) / 2) * k };
  const vp = $('graphViewport');
  if (vp) vp.setAttribute('transform', `translate(${graphState.view.x} ${graphState.view.y}) scale(${graphState.view.k})`);
}

function renderGraphExplorer(resetLayout = false) {
  const container = $('graphExplorer');
  const data = graphState.data;
  if (!data) {
    container.innerHTML = '<div class="empty-state">Pick any symbol from <strong>Ask &amp; Search</strong>, <strong>Route Traces</strong>, <strong>Time Machine</strong>, or <strong>Codebase X-Ray</strong> to launch its interactive graph.</div>';
    return;
  }
  container.classList.toggle('is-expanded', graphState.expanded);

  const { nodes, edges, nodeById } = buildVisibleGraph();
  const focusId = nodeById[graphState.selectedNodeId] ? graphState.selectedNodeId : data.root_symbol_id;
  graphState.selectedNodeId = focusId;
  const metrics = computeBlastMetrics(focusId, nodes, edges);
  if (resetLayout || !graphState.positions[focusId]) layoutGraph(data.root_symbol_id, nodes, edges, metrics);

  const rootNode = nodeById[data.root_symbol_id];
  const focusNode = nodeById[focusId];
  const selectedEdge = edges.find(e => e.id === graphState.selectedEdgeId) || null;
  const activeIds = new Set([focusId, ...metrics.upstream.keys(), ...metrics.downstream.keys()]);

  let roleLabel = 'Selected symbol';
  if (focusId === data.root_symbol_id) roleLabel = 'Root symbol';
  else if (metrics.upstream.has(focusId)) roleLabel = `Upstream +${metrics.upstream.get(focusId)} hop`;

  container.innerHTML = `
    <div class="graph-header">
      <div>
        <div class="meta">
          <span class="tag is-primary is-light">Interactive Graph</span>
          <span class="tag is-light">${escapeHtml(data.graph_backend)}</span>
          <span>commit ${escapeHtml(data.commit_hash.slice(0, 12))}</span>
          ${data.truncated ? '<span class="tag is-warning is-light">Capped</span>' : ''}
        </div>
        <h3 class="title is-5 graph-title">${escapeHtml(rootNode?.name || 'Symbol graph')}</h3>
      </div>
      <div class="buttons are-small mb-0">
        <button type="button" class="button is-light" id="graphExpand">${graphState.expanded ? 'Exit fullscreen' : 'Fullscreen'}</button>
      </div>
    </div>
    <div class="graph-toolbar">
      <div class="graph-controls">
        <button type="button" class="button is-small ${graphState.mode === 'blast' ? 'is-active' : 'is-light'}" id="modeBlast">Blast Radius</button>
        <button type="button" class="button is-small ${graphState.mode === 'kind' ? 'is-active' : 'is-light'}" id="modeKind">By Kind</button>
        <div class="cm-select"><select id="graphDepth" aria-label="Graph depth">
          <option value="1" ${graphState.depth === 1 ? 'selected' : ''}>1 hop</option>
          <option value="2" ${graphState.depth === 2 ? 'selected' : ''}>2 hops</option>
          <option value="3" ${graphState.depth === 3 ? 'selected' : ''}>3 hops</option>
        </select></div>
        <div class="cm-select"><select id="graphEdgeFilter" aria-label="Edge filter">
          <option value="ALL" ${graphState.edgeKind === 'ALL' ? 'selected' : ''}>All edges</option>
          <option value="CALLS" ${graphState.edgeKind === 'CALLS' ? 'selected' : ''}>CALLS only</option>
          <option value="IMPORTS" ${graphState.edgeKind === 'IMPORTS' ? 'selected' : ''}>IMPORTS only</option>
        </select></div>
        <label class="checkbox is-size-7 muted ml-1">
          <input type="checkbox" id="graphUnresolved" ${graphState.showUnresolved ? 'checked' : ''}> Unresolved
        </label>
      </div>
      <div class="graph-controls">
        <button type="button" class="button is-small is-light" id="zoomIn" title="Zoom in">+</button>
        <button type="button" class="button is-small is-light" id="zoomOut" title="Zoom out">−</button>
        <button type="button" class="button is-small is-light" id="zoomFit">Fit</button>
        <button type="button" class="button is-small is-light" id="graphRelayout">Reset</button>
      </div>
    </div>
    <div class="graph-stats">
      <span class="stat-pill is-info">Nodes: ${nodes.length} · Edges: ${edges.length}</span>
      <span class="stat-pill is-danger">Direct callers: ${metrics.directCallers}</span>
      <span class="stat-pill is-warn">Upstream blast radius: ${metrics.upstream.size}</span>
      <span class="stat-pill">Callees / refs: ${metrics.downstream.size}</span>
      <span class="stat-pill">Affected files: ${metrics.impactedFiles.size}</span>
    </div>
    <div class="graph-shell">
      <div class="graph-canvas-wrap">
        <svg class="graph-svg" id="graphSvg" role="img" aria-label="Symbol relationship graph">
          <defs>
            <marker id="arrowDefault" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#94a3b8"/></marker>
            <marker id="arrowUpstream" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#fb7185"/></marker>
            <marker id="arrowDownstream" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#60a5fa"/></marker>
          </defs>
          <g id="graphViewport"></g>
        </svg>
        <div class="graph-legend">
          ${graphState.mode === 'kind' ? `
            <span><i class="legend-dot" style="background:#818cf8"></i>Function</span>
            <span><i class="legend-dot" style="background:#38bdf8"></i>Method</span>
            <span><i class="legend-dot" style="background:#e879f9"></i>Class</span>
            <span><i class="legend-dot" style="background:#94a3b8"></i>Module</span>
            <span><i class="legend-dot" style="background:#34d399"></i>Interface</span>
          ` : `
            <span><i class="legend-dot" style="background:#5b54d6"></i>Focus</span>
            <span><i class="legend-dot" style="background:#fb7185"></i>+1 Caller</span>
            <span><i class="legend-dot" style="background:#fbbf24"></i>+2+ Upstream</span>
            <span><i class="legend-dot" style="background:#60a5fa"></i>Callee</span>
          `}
          <span>Drag node · Double-click to re-center</span>
        </div>
      </div>
      <aside class="graph-inspector">
        ${selectedEdge ? `
          <div class="meta"><span class="tag is-warning is-light">${escapeHtml(selectedEdge.kind)}</span><span>${escapeHtml(selectedEdge.confidence)}</span></div>
          <div><strong>${escapeHtml(nodeById[selectedEdge.source_symbol_id]?.name || '')}</strong> → <strong>${escapeHtml(nodeById[selectedEdge.target_symbol_id]?.name || '')}</strong></div>
          <div class="muted is-size-7">${escapeHtml(selectedEdge.path)}:${selectedEdge.start_line}–${selectedEdge.end_line}</div>
          <pre class="code-snippet">${escapeHtml(selectedEdge.evidence)}</pre>
        ` : focusNode ? `
          <div class="meta"><span class="tag is-link is-light">${escapeHtml(focusNode.kind)}</span><span class="tag is-light">${escapeHtml(roleLabel)}</span></div>
          <div style="font-weight:700; overflow-wrap:anywhere;">${escapeHtml(focusNode.name)}</div>
          <div class="muted is-size-7">${escapeHtml(focusNode.path)}:${focusNode.start_line}–${focusNode.end_line}</div>
          ${!focusNode.virtual ? `
            <div class="buttons are-small mb-0">
              <button type="button" class="button is-primary" id="recenterNode">Re-center</button>
              <button type="button" class="button is-light" id="askImpactNode">Ask impact</button>
              <button type="button" class="button is-light" id="viewFileNode">View file</button>
            </div>
          ` : '<div class="muted is-size-7">External or unresolved target from parser evidence.</div>'}
          <pre class="code-snippet">${escapeHtml(focusNode.source || '(no source excerpt)')}</pre>
        ` : '<div class="muted">Click any node or edge to inspect evidence.</div>'}
      </aside>
    </div>
  `;

  const vp = $('graphViewport');
  const ns = 'http://www.w3.org/2000/svg';
  const edgeElements = new Map();

  for (const edge of edges) {
    const p1 = graphState.positions[edge.source_symbol_id], p2 = graphState.positions[edge.target_symbol_id];
    if (!p1 || !p2) continue;
    const isUp = edge.target_symbol_id === focusId || (metrics.upstream.has(edge.source_symbol_id) && (metrics.upstream.has(edge.target_symbol_id) || edge.target_symbol_id === focusId));
    const isDown = edge.source_symbol_id === focusId || metrics.downstream.has(edge.source_symbol_id);
    const dimmed = graphState.mode === 'blast' && !(activeIds.has(edge.source_symbol_id) && activeIds.has(edge.target_symbol_id));
    let stroke = '#64748b', marker = 'url(#arrowDefault)', sw = 1.6;
    if (edge.id === graphState.selectedEdgeId) { stroke = isDark() ? '#ffffff' : '#17213b'; sw = 2.8; }
    else if (graphState.mode === 'blast' && isUp) { stroke = '#fb7185'; marker = 'url(#arrowUpstream)'; sw = 2; }
    else if (graphState.mode === 'blast' && isDown) { stroke = '#60a5fa'; marker = 'url(#arrowDownstream)'; sw = 1.9; }

    const path = document.createElementNS(ns, 'path');
    path.setAttribute('class', `graph-edge${dimmed ? ' is-dimmed' : ''}`);
    path.setAttribute('d', edgePathD(p1, p2, edge.source_symbol_id === edge.target_symbol_id));
    path.setAttribute('stroke', stroke);
    path.setAttribute('stroke-width', String(sw));
    if (edge.kind === 'IMPORTS' || nodeById[edge.target_symbol_id]?.virtual) path.setAttribute('stroke-dasharray', '5 4');
    path.setAttribute('marker-end', marker);
    const title = document.createElementNS(ns, 'title');
    title.textContent = `${edge.kind} (${edge.confidence}): ${edge.evidence}`;
    path.appendChild(title);
    path.addEventListener('click', ev => { ev.stopPropagation(); graphState.selectedEdgeId = edge.id; renderGraphExplorer(false); });
    vp.appendChild(path);
    edgeElements.set(edge.id, { path, edge });
  }

  const updateEdges = () => {
    for (const { path, edge } of edgeElements.values()) {
      const p1 = graphState.positions[edge.source_symbol_id], p2 = graphState.positions[edge.target_symbol_id];
      if (p1 && p2) path.setAttribute('d', edgePathD(p1, p2, edge.source_symbol_id === edge.target_symbol_id));
    }
  };

  for (const node of nodes) {
    const p = graphState.positions[node.id];
    if (!p) continue;
    const colors = nodeColors(node, focusId, metrics);
    const dimmed = graphState.mode === 'blast' && !activeIds.has(node.id);
    const g = document.createElementNS(ns, 'g');
    g.setAttribute('class', `graph-node${dimmed ? ' is-dimmed' : ''}`);
    g.setAttribute('transform', `translate(${p.x} ${p.y})`);

    const rect = document.createElementNS(ns, 'rect');
    rect.setAttribute('x', '-92'); rect.setAttribute('y', '-25');
    rect.setAttribute('width', '184'); rect.setAttribute('height', '50');
    rect.setAttribute('rx', '10');
    rect.setAttribute('fill', colors.fill);
    rect.setAttribute('stroke', colors.stroke);
    rect.setAttribute('stroke-width', node.id === focusId ? '2.5' : '1.4');
    if (colors.dash) rect.setAttribute('stroke-dasharray', colors.dash);

    const label = document.createElementNS(ns, 'text');
    label.setAttribute('x', '-80'); label.setAttribute('y', '-3');
    label.setAttribute('fill', colors.text);
    label.setAttribute('font-size', '12');
    label.setAttribute('font-weight', '700');
    label.textContent = shortLabel(node.name, 22);

    const sub = document.createElementNS(ns, 'text');
    sub.setAttribute('x', '-80'); sub.setAttribute('y', '14');
    sub.setAttribute('fill', colors.sub);
    sub.setAttribute('font-size', '10.5');
    const hopBadge = metrics.upstream.has(node.id) ? ` · +${metrics.upstream.get(node.id)} caller` : (metrics.downstream.has(node.id) ? ` · +${metrics.downstream.get(node.id)} callee` : '');
    sub.textContent = `${node.kind}${hopBadge}`;

    const title = document.createElementNS(ns, 'title');
    title.textContent = `${node.name}\n${node.path}:${node.start_line}–${node.end_line}`;
    g.append(rect, label, sub, title);

    let dragStart = null, moved = false;
    g.addEventListener('pointerdown', ev => { ev.stopPropagation(); dragStart = { clientX: ev.clientX, clientY: ev.clientY, x: p.x, y: p.y }; moved = false; g.setPointerCapture(ev.pointerId); });
    g.addEventListener('pointermove', ev => {
      if (!dragStart) return;
      const dx = (ev.clientX - dragStart.clientX) / graphState.view.k;
      const dy = (ev.clientY - dragStart.clientY) / graphState.view.k;
      if (Math.hypot(dx, dy) > 3) moved = true;
      p.x = dragStart.x + dx; p.y = dragStart.y + dy;
      g.setAttribute('transform', `translate(${p.x} ${p.y})`);
      updateEdges();
    });
    g.addEventListener('pointerup', () => {
      if (!dragStart) return;
      dragStart = null;
      if (!moved) { graphState.selectedNodeId = node.id; graphState.selectedEdgeId = null; renderGraphExplorer(false); }
    });
    if (!node.virtual) g.addEventListener('dblclick', ev => { ev.stopPropagation(); openGraphExplorer(graphState.repo, node.id); });
    vp.appendChild(g);
  }

  if (resetLayout) fitGraphView(nodes);
  else vp.setAttribute('transform', `translate(${graphState.view.x} ${graphState.view.y}) scale(${graphState.view.k})`);

  const svg = $('graphSvg');
  let panStart = null;
  svg.addEventListener('pointerdown', ev => {
    if (ev.target !== svg) return;
    panStart = { clientX: ev.clientX, clientY: ev.clientY, vx: graphState.view.x, vy: graphState.view.y };
    svg.classList.add('is-panning');
    svg.setPointerCapture(ev.pointerId);
  });
  svg.addEventListener('pointermove', ev => {
    if (!panStart) return;
    graphState.view.x = panStart.vx + (ev.clientX - panStart.clientX);
    graphState.view.y = panStart.vy + (ev.clientY - panStart.clientY);
    vp.setAttribute('transform', `translate(${graphState.view.x} ${graphState.view.y}) scale(${graphState.view.k})`);
  });
  svg.addEventListener('pointerup', () => { panStart = null; svg.classList.remove('is-panning'); });
  svg.addEventListener('wheel', ev => {
    ev.preventDefault();
    const factor = ev.deltaY < 0 ? 1.12 : 0.89;
    const rect = svg.getBoundingClientRect();
    const mx = ev.clientX - rect.left, my = ev.clientY - rect.top;
    const nextK = Math.max(0.25, Math.min(2.5, graphState.view.k * factor));
    graphState.view.x = mx - (mx - graphState.view.x) * (nextK / graphState.view.k);
    graphState.view.y = my - (my - graphState.view.y) * (nextK / graphState.view.k);
    graphState.view.k = nextK;
    vp.setAttribute('transform', `translate(${graphState.view.x} ${graphState.view.y}) scale(${graphState.view.k})`);
  }, { passive: false });

  $('graphExpand').addEventListener('click', () => { graphState.expanded = !graphState.expanded; renderGraphExplorer(false); fitGraphView(nodes); });
  $('modeBlast').addEventListener('click', () => { graphState.mode = 'blast'; renderGraphExplorer(false); });
  $('modeKind').addEventListener('click', () => { graphState.mode = 'kind'; renderGraphExplorer(false); });
  $('graphDepth').addEventListener('change', ev => { graphState.depth = Number(ev.target.value); openGraphExplorer(graphState.repo, graphState.rootId, null, graphState.selectedNodeId); });
  $('graphEdgeFilter').addEventListener('change', ev => { graphState.edgeKind = ev.target.value; renderGraphExplorer(true); });
  $('graphUnresolved').addEventListener('change', ev => { graphState.showUnresolved = ev.target.checked; renderGraphExplorer(true); });
  $('zoomIn').addEventListener('click', () => { graphState.view.k = Math.min(2.5, graphState.view.k * 1.18); vp.setAttribute('transform', `translate(${graphState.view.x} ${graphState.view.y}) scale(${graphState.view.k})`); });
  $('zoomOut').addEventListener('click', () => { graphState.view.k = Math.max(0.25, graphState.view.k * 0.85); vp.setAttribute('transform', `translate(${graphState.view.x} ${graphState.view.y}) scale(${graphState.view.k})`); });
  $('zoomFit').addEventListener('click', () => fitGraphView(nodes));
  $('graphRelayout').addEventListener('click', () => renderGraphExplorer(true));
  if ($('recenterNode')) $('recenterNode').addEventListener('click', () => openGraphExplorer(graphState.repo, focusNode.id));
  if ($('askImpactNode')) $('askImpactNode').addEventListener('click', () => {
    $('query').value = `What is the impact of changing ${focusNode.name}?`;
    graphState.expanded = false;
    container.classList.remove('is-expanded');
    investigate();
  });
  if ($('viewFileNode')) $('viewFileNode').addEventListener('click', () => openFileDrawer(graphState.repo, focusNode.path, data.commit_hash, focusNode.start_line, focusNode.end_line));
}

async function openGraphExplorer(repo, symbolId, triggerButton, preserveSelectedId = null) {
  if (triggerButton) triggerButton.disabled = true;
  switchTab('graph');
  setStatus('Loading interactive relationship graph…');
  try {
    const graph = await request(`${api}/repositories/${repo}/symbols/${symbolId}/graph?depth=${graphState.depth}&max_nodes=80`);
    graphState.repo = repo;
    graphState.rootId = symbolId;
    graphState.data = graph;
    graphState.selectedNodeId = preserveSelectedId || symbolId;
    graphState.selectedEdgeId = null;
    graphState.positions = {};
    renderGraphExplorer(true);
    setStatus(`Loaded graph: ${graph.nodes.length} symbols and ${graph.edges.length} relationship edges.`);
  } catch (error) { setStatus(error.message); }
  finally { if (triggerButton) triggerButton.disabled = false; }
}

async function loadRouteTraces() {
  const repo = $('repository').value;
  if (!repo) { setStatus('Select a repository first.'); return; }
  switchTab('traces');
  const btn = $('showTraces'), panel = $('featurePanel');
  btn.disabled = true; setStatus('Tracing API routes, cross-file callees, and tests…');
  try {
    const data = await request(`${api}/repositories/${repo}/traces`);
    const cards = (data.routes || []).map(item => {
      const methodColor = item.method === 'GET' ? 'is-info' : (item.method === 'POST' ? 'is-primary' : (item.method === 'DELETE' ? 'is-danger' : 'is-warning'));
      const callees = item.callees.length
        ? item.callees.map(c => `<button type="button" class="trace-chip trace-graph-btn" data-symbol="${escapeHtml(c.symbol_id)}" title="${escapeHtml(c.path)}:${c.start_line} (${escapeHtml(c.confidence)})">→ ${escapeHtml(c.name)} <span class="muted">(${escapeHtml(c.path.split('/').pop())})</span></button>`).join('')
        : '<span class="muted is-size-7">No downstream indexed callees</span>';
      const tests = item.tests.length
        ? item.tests.map(t => `<button type="button" class="trace-chip is-test trace-graph-btn" data-symbol="${escapeHtml(t.symbol_id)}" title="${escapeHtml(t.path)}:${t.start_line} (${escapeHtml(t.evidence_type)})">✓ ${escapeHtml(t.name)}</button>`).join('')
        : '<span class="muted is-size-7">No matched tests</span>';
      return `
        <article class="trace-card">
          <div class="trace-route">
            <span class="tag ${methodColor} is-light">${escapeHtml(item.method)}</span>
            <span>${escapeHtml(item.route)}</span>
            <button type="button" class="button is-small is-light ml-auto trace-graph-btn" data-symbol="${escapeHtml(item.handler.symbol_id)}">Graph</button>
          </div>
          <div class="muted is-size-7 mt-1">Handler: <strong>${escapeHtml(item.handler.name)}</strong> (${escapeHtml(item.handler.path)}:${item.handler.start_line}–${item.handler.end_line})</div>
          <div class="trace-chain">${callees}</div>
          <div class="trace-chain">${tests}</div>
        </article>
      `;
    }).join('');
    panel.innerHTML = `
      <div class="feature-header">
        <div><span class="tag is-link is-light">Route-to-Test Trace</span><span class="muted is-size-7 ml-2">commit ${escapeHtml(data.commit_hash.slice(0, 12))} · ${(data.routes || []).length} route(s)</span></div>
      </div>
      <div class="trace-list">${cards || '<div class="empty-state">No HTTP route decorators detected in this commit.</div>'}</div>
    `;
    panel.querySelectorAll('.trace-graph-btn').forEach(el => el.addEventListener('click', () => openGraphExplorer(repo, el.dataset.symbol, el)));
    setStatus(`Found ${(data.routes || []).length} route trace(s) in commit ${data.commit_hash.slice(0, 12)}.`);
  } catch (error) { setStatus(error.message); }
  finally { btn.disabled = false; }
}

async function pollIngestion(jobId) {
  let current = await request(`${api}/ingestions/${jobId}`);
  while (current.state === 'queued' || current.state === 'running') {
    await new Promise(resolve => setTimeout(resolve, 900));
    current = await request(`${api}/ingestions/${jobId}`);
  }
  if (current.state !== 'succeeded') throw new Error(current.error || 'Indexing failed.');
  return current;
}

async function loadTimeMachine(baseCommit = null, targetCommit = null) {
  const repo = $('repository').value;
  if (!repo) { setStatus('Select a repository first.'); return; }
  switchTab('diff');
  const btn = $('showDiff'), panel = $('featurePanel');
  btn.disabled = true; setStatus('Loading commit history and symbol diff…');
  try {
    const ingestions = (await request(`${api}/repositories/${repo}/ingestions`)).filter(i => i.state === 'succeeded' && i.commit_hash);
    if (!ingestions.length) {
      panel.innerHTML = '<div class="empty-state">No indexed commits yet for this repository.</div>';
      setStatus('No indexed commits available.');
      return;
    }
    const effectiveTarget = targetCommit || ingestions[0].commit_hash;
    const effectiveBase = baseCommit || (ingestions[1]?.commit_hash || ingestions[0].commit_hash);
    let diffData = null;
    if (ingestions.length >= 2) {
      diffData = await request(`${api}/repositories/${repo}/diff?base=${encodeURIComponent(effectiveBase)}&target=${encodeURIComponent(effectiveTarget)}`);
    }
    const optionsHtml = selected => ingestions.map(item => `<option value="${escapeHtml(item.commit_hash)}" ${item.commit_hash === selected ? 'selected' : ''}>${escapeHtml(item.commit_hash.slice(0, 10))} (${item.symbols_indexed} syms)</option>`).join('');
    const summary = diffData?.summary || {};
    const renderSymbolRows = (items, kindTag, badgeFn) => items.slice(0, 20).map(item => `
      <div class="diff-row">
        <div>
          <span class="tag ${kindTag} is-light mr-1">${escapeHtml(item.kind)}</span>
          <strong>${escapeHtml(item.name)}</strong>
          <span class="muted">· ${escapeHtml(item.path)}:${item.start_line}–${item.end_line}</span>
          ${badgeFn(item)}
        </div>
        ${item.symbol_id ? `<button type="button" class="button is-small is-light diff-graph-btn" data-symbol="${escapeHtml(item.symbol_id)}">Graph</button>` : ''}
      </div>
    `).join('');

    panel.innerHTML = `
      <div class="diff-controls">
        <div class="diff-row-group">
          <div class="field"><label class="label is-small" for="diffBase">Base commit</label><div class="control"><div class="cm-select"><select id="diffBase">${optionsHtml(effectiveBase)}</select></div></div></div>
          <div class="field"><label class="label is-small" for="diffTarget">Target commit</label><div class="control"><div class="cm-select"><select id="diffTarget">${optionsHtml(effectiveTarget)}</select></div></div></div>
          <button type="button" class="button is-small is-primary" id="runDiff" ${ingestions.length < 2 ? 'disabled' : ''}>Compare</button>
          <div class="field"><label class="label is-small" for="diffIndexRef">Index another commit / ref</label><div class="control"><input class="input" id="diffIndexRef" placeholder="e.g. 2e4bbe4 or main"></div></div>
          <button type="button" class="button is-small is-light" id="diffIndexBtn">Index &amp; compare</button>
        </div>
      </div>
      ${diffData ? `
        <div class="graph-stats">
          <span class="stat-pill is-info">Files: +${summary.files_added} / ~${summary.files_modified} / -${summary.files_removed}</span>
          <span class="stat-pill is-warn">Symbols added: +${summary.symbols_added}</span>
          <span class="stat-pill">Symbols modified: ~${summary.symbols_modified}</span>
          <span class="stat-pill is-danger">Symbols removed: -${summary.symbols_removed}</span>
          <span class="stat-pill">Call edges: +${summary.edges_added} / -${summary.edges_removed}</span>
        </div>
        <div class="diff-columns">
          <div class="diff-section">
            <h4>Modified symbols &amp; caller drift (${summary.symbols_modified})</h4>
            ${renderSymbolRows(diffData.symbols.modified, 'is-warning', item => {
              const delta = item.caller_delta > 0 ? `+${item.caller_delta}` : `${item.caller_delta}`;
              return `<span class="tag is-light ml-1">callers ${item.base_callers} → ${item.target_callers} (${delta})</span>`;
            }) || '<div class="muted is-size-7">No modified symbols between these commits.</div>'}
          </div>
          <div class="diff-section">
            <h4>Added symbols (${summary.symbols_added})</h4>
            ${renderSymbolRows(diffData.symbols.added, 'is-success', item => `<span class="tag is-light ml-1">callers: ${item.target_callers}</span>`) || '<div class="muted is-size-7">No added symbols.</div>'}
          </div>
          <div class="diff-section">
            <h4>Removed symbols (${summary.symbols_removed})</h4>
            ${renderSymbolRows(diffData.symbols.removed, 'is-danger', item => `<span class="tag is-light ml-1">had ${item.base_callers} caller(s)</span>`) || '<div class="muted is-size-7">No removed symbols.</div>'}
          </div>
          <div class="diff-section">
            <h4>Call edge changes (+${summary.edges_added} / -${summary.edges_removed})</h4>
            ${[
              ...diffData.edges.added.slice(0, 12).map(e => `<div class="diff-row"><div><span class="tag is-success is-light mr-1">+CALLS</span><strong>${escapeHtml(e.source_name)} → ${escapeHtml(e.target_name)}</strong> <span class="muted">(${escapeHtml(e.source_path)}:${e.start_line} · ${escapeHtml(e.confidence)})</span></div><button type="button" class="button is-small is-light diff-graph-btn" data-symbol="${escapeHtml(e.target_symbol_id)}">Graph</button></div>`),
              ...diffData.edges.removed.slice(0, 12).map(e => `<div class="diff-row"><div><span class="tag is-danger is-light mr-1">−CALLS</span><strong>${escapeHtml(e.source_name)} → ${escapeHtml(e.target_name)}</strong> <span class="muted">(${escapeHtml(e.source_path)}:${e.start_line})</span></div></div>`),
            ].join('') || '<div class="muted is-size-7">No resolved call-edge changes.</div>'}
          </div>
        </div>
      ` : '<div class="empty-state">Only one commit is indexed so far. Enter a parent commit hash above and click <strong>Index &amp; compare</strong>.</div>'}
    `;
    if ($('runDiff')) $('runDiff').addEventListener('click', () => loadTimeMachine($('diffBase').value, $('diffTarget').value));
    $('diffIndexBtn').addEventListener('click', async () => {
      const ref = $('diffIndexRef').value.trim();
      if (!ref) { setStatus('Enter a commit hash or branch name to index.'); return; }
      $('diffIndexBtn').disabled = true;
      setStatus(`Indexing ${ref} for comparison…`);
      try {
        const job = await request(`${api}/repositories/${repo}/ingestions`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ref }) });
        const completed = await pollIngestion(job.id);
        await loadTimeMachine(completed.commit_hash, effectiveTarget);
      } catch (error) { setStatus(error.message); }
      finally { if ($('diffIndexBtn')) $('diffIndexBtn').disabled = false; }
    });
    panel.querySelectorAll('.diff-graph-btn').forEach(el => el.addEventListener('click', () => openGraphExplorer(repo, el.dataset.symbol, el)));
    setStatus(diffData ? `Compared ${effectiveBase.slice(0, 12)} → ${effectiveTarget.slice(0, 12)}: +${summary.symbols_added} / ~${summary.symbols_modified} / -${summary.symbols_removed} symbols.` : 'Time Machine ready — index a second commit to diff.');
  } catch (error) { setStatus(error.message); }
  finally { btn.disabled = false; }
}

async function loadXray(commit = null) {
  const repo = $('repository').value;
  if (!repo) { setStatus('Select a repository first.'); return; }
  switchTab('xray');
  const btn = $('showXray'), panel = $('featurePanel');
  btn.disabled = true; setStatus('Running Codebase X-Ray across indexed symbols and call edges…');
  try {
    const [data, ingestions] = await Promise.all([
      request(`${api}/repositories/${repo}/xray${commit ? `?commit=${encodeURIComponent(commit)}` : ''}`),
      request(`${api}/repositories/${repo}/ingestions`),
    ]);
    const commits = ingestions.filter(i => i.state === 'succeeded' && i.commit_hash);
    const ov = data.overview;
    const langPalette = ['#6366f1', '#38bdf8', '#10b981', '#f59e0b', '#fb7185', '#a855f7'];
    const maxIn = Math.max(1, ...(data.hubs || []).map(h => h.fan_in));
    const maxHot = Math.max(1, ...(data.hotspots || []).map(h => h.fan_out * 8 + h.line_count));
    const maxUnres = Math.max(1, ...(data.unresolved_files || []).map(f => f.unresolved_calls));
    panel.innerHTML = `
      <div class="feature-header">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span class="tag is-primary is-light">Codebase X-Ray</span>
          <div class="cm-select"><select id="xrayCommit" aria-label="X-Ray commit" style="height:30px;font-size:12px;padding:0 8px;">${commits.map(c => `<option value="${escapeHtml(c.commit_hash)}" ${c.commit_hash === data.commit_hash ? 'selected' : ''}>commit ${escapeHtml(c.commit_hash.slice(0, 10))} (${c.symbols_indexed} syms)</option>`).join('')}</select></div>
        </div>
      </div>
      <div class="graph-stats">
        <span class="stat-pill is-info">Files: ${ov.files} · Symbols: ${ov.symbols}</span>
        <span class="stat-pill">Resolved calls: ${ov.resolved_calls}</span>
        <span class="stat-pill is-warn">Unresolved calls: ${ov.unresolved_calls}</span>
        <span class="stat-pill is-danger">Orphan functions: ${ov.orphan_count}</span>
      </div>
      <div class="xray-bar">${data.languages.map((l, idx) => `<div style="width:${l.pct}%;background:${langPalette[idx % langPalette.length]}" title="${escapeHtml(l.language)}: ${l.files} files (${l.pct}%)"></div>`).join('')}</div>
      <div class="meta">${data.languages.map((l, idx) => `<span><i class="legend-dot" style="background:${langPalette[idx % langPalette.length]}"></i>${escapeHtml(l.language)} ${l.pct}% (${l.files}f / ${l.symbols}s)</span>`).join('')}</div>
      <div class="xray-grid">
        <div class="xray-card">
          <h4>Architectural Hubs (Highest Fan-In)</h4>
          ${data.hubs.map(h => `
            <div class="diff-row">
              <div>
                <strong>${escapeHtml(h.name)}</strong> <span class="tag is-info is-light">${h.fan_in} callers</span>
                <div class="muted is-size-7">${escapeHtml(h.path)}:${h.start_line} · ${h.fan_out} callees · ${h.line_count}L</div>
                <div class="meter-track"><div class="meter-fill" style="width:${Math.round(100 * h.fan_in / maxIn)}%"></div></div>
              </div>
              <button type="button" class="button is-small is-light xray-graph-btn" data-symbol="${escapeHtml(h.symbol_id)}">Graph</button>
            </div>
          `).join('') || '<div class="muted is-size-7">No resolved callers indexed yet.</div>'}
        </div>
        <div class="xray-card">
          <h4>Complexity &amp; Fan-Out Hotspots</h4>
          ${data.hotspots.map(h => `
            <div class="diff-row">
              <div>
                <strong>${escapeHtml(h.name)}</strong> <span class="tag is-warning is-light">${h.line_count}L · ${h.fan_out} out</span>
                <div class="muted is-size-7">${escapeHtml(h.path)}:${h.start_line} · ${h.fan_in} callers</div>
                <div class="meter-track"><div class="meter-fill" style="width:${Math.round(100 * (h.fan_out * 8 + h.line_count) / maxHot)};background:#f59e0b"></div></div>
              </div>
              <button type="button" class="button is-small is-light xray-graph-btn" data-symbol="${escapeHtml(h.symbol_id)}">Graph</button>
            </div>
          `).join('') || '<div class="muted is-size-7">No symbols indexed.</div>'}
        </div>
        <div class="xray-card">
          <h4>Orphan Radar (0 Indexed Callers)</h4>
          <p class="muted is-size-7 mb-2">Excludes tests, routes, and dunder methods; may include CLI entry points or dynamic dispatch.</p>
          ${data.orphans.slice(0, 8).map(o => `
            <div class="diff-row">
              <div>
                <strong>${escapeHtml(o.name)}</strong> <span class="tag is-danger is-light">${o.line_count}L</span>
                <div class="muted is-size-7">${escapeHtml(o.path)}:${o.start_line}–${o.end_line}</div>
              </div>
              <button type="button" class="button is-small is-light xray-graph-btn" data-symbol="${escapeHtml(o.symbol_id)}">Graph</button>
            </div>
          `).join('') || '<div class="muted is-size-7">No orphan functions detected.</div>'}
        </div>
        <div class="xray-card">
          <h4>Unresolved Call Density by File</h4>
          ${data.unresolved_files.map(f => `
            <div class="diff-row">
              <div style="width:100%">
                <strong>${escapeHtml(f.path)}</strong> <span class="muted">(${f.unresolved_calls} unresolved / ${f.resolved_calls} resolved)</span>
                <div class="meter-track"><div class="meter-fill" style="width:${Math.round(100 * f.unresolved_calls / maxUnres)};background:#fb7185"></div></div>
              </div>
              <button type="button" class="button is-small is-light xray-file-btn" data-path="${escapeHtml(f.path)}">File</button>
            </div>
          `).join('') || '<div class="muted is-size-7">Zero unresolved calls.</div>'}
        </div>
      </div>
    `;
    if ($('xrayCommit')) $('xrayCommit').addEventListener('change', ev => loadXray(ev.target.value));
    panel.querySelectorAll('.xray-graph-btn').forEach(el => el.addEventListener('click', () => openGraphExplorer(repo, el.dataset.symbol, el)));
    panel.querySelectorAll('.xray-file-btn').forEach(el => el.addEventListener('click', () => openFileDrawer(repo, el.dataset.path, data.commit_hash)));
    setStatus(`X-Ray complete: ${ov.symbols} symbols across ${ov.files} files (${ov.resolved_calls} resolved, ${ov.orphan_count} orphan candidates).`);
  } catch (error) { setStatus(error.message); }
  finally { btn.disabled = false; }
}

/* --- Workspaces 2..6 --- */
function renderGithubShell() {
  loadGithubWorkspace();
}

async function loadGithubWorkspace() {
  const container = $('workspaceGithub');
  const repo = $('repository').value;
  setStatus('Loading GitHub installations, PR intelligence, checks, and webhooks…');
  try {
    const [installations, deliveries, overview, analyses, checkRuns, archRules] = await Promise.all([
      request(`${api}/github/installations`),
      request(`${api}/github/webhooks?limit=20`),
      repo ? request(`${api}/repositories/${repo}/github/overview`) : Promise.resolve(null),
      repo ? request(`${api}/repositories/${repo}/pr-analyses`).catch(() => []) : Promise.resolve([]),
      repo ? request(`${api}/repositories/${repo}/check-runs`).catch(() => []) : Promise.resolve([]),
      repo ? request(`${api}/repositories/${repo}/architecture-rules`).catch(() => []) : Promise.resolve([]),
    ]);

    const badge = state => {
      const cls = ['succeeded', 'processed', 'active', 'open', 'merged', 'success', 'low'].includes(state)
        ? 'is-success'
        : (['failed', 'closed', 'removed', 'failure', 'critical', 'action_required', 'high'].includes(state)
          ? 'is-danger'
          : (['medium', 'warning', 'neutral'].includes(state) ? 'is-warning' : 'is-light'));
      return `<span class="tag ${cls} is-light">${escapeHtml(state)}</span>`;
    };

    const branches = overview?.branches || [];
    const commits = overview?.commits || [];
    const prs = overview?.pull_requests || [];
    const issues = overview?.issues || [];
    const releases = overview?.releases || [];
    const headSha = commits[0]?.sha || branches[0]?.head_sha || 'HEAD';
    const baseSha = commits[1]?.sha || headSha;
    const defaultBranch = overview?.default_branch || branches.find(b => b.is_default)?.name || 'main';
    const latestAnalysis = analyses[0] || null;

    container.innerHTML = `
      <div class="feature-header">
        <div class="meta">
          <span class="tag is-info is-light">GitHub Intelligence</span>
          <span class="tag is-light">${overview?.github_full_name ? escapeHtml(overview.github_full_name) : (repo ? 'Local Git repo' : 'No repo selected')}</span>
          <span class="muted is-size-7">${branches.length} branches · ${commits.length} commits · ${prs.length} PRs · ${analyses.length} analyses · ${checkRuns.length} check runs</span>
        </div>
        <div class="buttons are-small mb-0">
          ${repo ? '<button type="button" class="button is-primary" id="ghSyncRepoBtn">Sync Git metadata</button>' : ''}
          <button type="button" class="button is-light" id="ghRefreshBtn">Refresh</button>
        </div>
      </div>

      <div class="ops-grid">
        <div class="ops-card">
          <h4>PR Impact &amp; Diff Analyzer</h4>
          <p class="muted is-size-7 mb-2">Map modified diff lines to indexed symbols, callers, affected routes, test coverage gaps, and explainable risk.</p>
          <div class="diff-row-group mb-3">
            <div class="field"><label class="label is-small" for="prBaseInput">Base commit</label><div class="control"><input class="input is-small" id="prBaseInput" value="${escapeHtml(baseSha.slice(0, 12))}"></div></div>
            <div class="field"><label class="label is-small" for="prHeadInput">Head commit</label><div class="control"><input class="input is-small" id="prHeadInput" value="${escapeHtml(headSha.slice(0, 12))}"></div></div>
            <button type="button" class="button is-small is-primary" id="prRunAnalyzeBtn" ${repo ? '' : 'disabled'}>Analyze Diff &amp; Check</button>
          </div>
          <div class="muted is-size-7 mb-2">Pull Requests (${prs.length})</div>
          ${prs.map(pr => `
            <div class="diff-row">
              <div>
                <strong>#${pr.number} ${escapeHtml(pr.title)}</strong>
                <div class="muted is-size-7">${escapeHtml(pr.base_ref)} ← ${escapeHtml(pr.head_ref)} · <code>${escapeHtml(pr.head_sha.slice(0, 7))}</code></div>
              </div>
              <div class="buttons are-small mb-0">
                ${badge(pr.state)}
                <button type="button" class="button is-small is-info is-light pr-analyze-num-btn" data-pr="${pr.number}">Analyze</button>
              </div>
            </div>
          `).join('') || '<div class="muted is-size-7">No PRs synced yet — use commit analyzer above or simulate a PR webhook.</div>'}
        </div>

        <div class="ops-card">
          <h4>GitHub Check Runs (${checkRuns.length})</h4>
          ${checkRuns.map(cr => `
            <div class="diff-row">
              <div>
                <strong>${escapeHtml(cr.name)}</strong> ${badge(cr.conclusion || cr.status)}
                <div class="muted is-size-7">${escapeHtml(cr.title)} · <code>${escapeHtml(cr.head_sha.slice(0, 7))}</code> · ${cr.annotations.length} annotation(s)</div>
              </div>
              <button type="button" class="button is-small is-light gh-rerun-check-btn" data-check="${cr.id}">Rerun</button>
            </div>
          `).join('') || '<div class="muted is-size-7 mb-2">Run PR analysis to generate commit-pinned Check Runs and inline annotations.</div>'}
          ${checkRuns[0]?.annotations?.length ? `
            <div class="muted is-size-7 mt-3 mb-2">Latest check annotations (${checkRuns[0].annotations.length}):</div>
            ${checkRuns[0].annotations.slice(0, 6).map(a => `
              <div class="diff-row">
                <div>
                  ${badge(a.annotation_level)} <strong>${escapeHtml(a.title)}</strong>
                  <div class="muted is-size-7"><code>${escapeHtml(a.path)}:${a.start_line}-${a.end_line}</code> — ${escapeHtml(a.message)}</div>
                </div>
                <button type="button" class="button is-small is-light gh-open-file-btn" data-path="${escapeHtml(a.path)}" data-commit="${escapeHtml(checkRuns[0].head_sha)}">File</button>
              </div>
            `).join('')}
          ` : ''}
        </div>

        <div class="ops-card">
          <h4>Architecture Boundary Rules (${archRules.length})</h4>
          <div class="diff-row-group mb-3">
            <div class="field"><label class="label is-small" for="archName">Rule name</label><div class="control"><input class="input is-small" id="archName" placeholder="No routes calling db directly"></div></div>
            <div class="field"><label class="label is-small" for="archSrc">Source glob</label><div class="control"><input class="input is-small" id="archSrc" placeholder="src/codemind/codeintel/*"></div></div>
            <div class="field"><label class="label is-small" for="archDst">Forbidden glob</label><div class="control"><input class="input is-small" id="archDst" placeholder="*db*"></div></div>
            <button type="button" class="button is-small is-primary" id="archAddBtn" ${repo ? '' : 'disabled'}>Add rule</button>
          </div>
          ${archRules.map(r => `
            <div class="diff-row">
              <div>
                <strong>${escapeHtml(r.name)}</strong> ${badge(r.severity)}
                <div class="muted is-size-7"><code>${escapeHtml(r.source_pattern)}</code> ↛ <code>${escapeHtml(r.forbidden_target_pattern)}</code></div>
              </div>
              <button type="button" class="button is-small is-danger is-light arch-del-btn" data-rule="${r.id}">Delete</button>
            </div>
          `).join('') || '<div class="muted is-size-7">No architecture boundary rules defined yet.</div>'}
        </div>

        <div class="ops-card">
          <h4>Webhook Event Simulator &amp; Installations (${installations.length})</h4>
          <div class="diff-row-group mb-2">
            <div class="field"><label class="label is-small" for="ghInstId">Inst ID</label><div class="control"><input class="input is-small" id="ghInstId" type="number" min="1" placeholder="904210"></div></div>
            <div class="field"><label class="label is-small" for="ghInstLogin">Login</label><div class="control"><input class="input is-small" id="ghInstLogin" placeholder="acme-org"></div></div>
            <button type="button" class="button is-small is-primary" id="ghAddInstBtn">Register</button>
          </div>
          <div class="diff-row-group mb-3">
            <div class="field">
              <label class="label is-small" for="ghSimEvent">Webhook event</label>
              <div class="control"><div class="cm-select is-small">
                <select id="ghSimEvent">
                  <option value="pull_request">pull_request (opened)</option>
                  <option value="push">push (commit)</option>
                  <option value="issues">issues (opened)</option>
                  <option value="release">release (published)</option>
                </select>
              </div></div>
            </div>
            <div class="field"><label class="label is-small" for="ghSimTitle">Title / Tag</label><div class="control"><input class="input is-small" id="ghSimTitle" placeholder="feat: improve impact analysis"></div></div>
            <button type="button" class="button is-small is-light" id="ghSimSendBtn" ${repo ? '' : 'disabled'}>Simulate</button>
          </div>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead><tr><th>Type / Event</th><th>Target</th><th>Status</th></tr></thead>
              <tbody>
                ${installations.map(inst => `<tr><td><strong>App #${inst.installation_id}</strong></td><td>${escapeHtml(inst.account_login)}</td><td>${badge(inst.status)}</td></tr>`).join('')}
                ${deliveries.slice(0, 5).map(d => `<tr><td>${escapeHtml(d.event_name)}${d.action ? ` (${escapeHtml(d.action)})` : ''}</td><td class="muted">${escapeHtml(d.repository_full_name || '—')}</td><td>${badge(d.status)}</td></tr>`).join('')}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      ${latestAnalysis ? `
        <div class="ops-card mt-4">
          <div class="feature-header mb-3">
            <div class="meta">
              <span class="tag is-info is-light">Latest PR Analysis</span>
              <strong>${latestAnalysis.pr_number ? `PR #${latestAnalysis.pr_number}` : `${escapeHtml(latestAnalysis.base_commit.slice(0, 7))}..${escapeHtml(latestAnalysis.head_commit.slice(0, 7))}`}</strong>
              <span class="tag is-dark">Risk ${latestAnalysis.risk_score}/100</span>
              ${badge(latestAnalysis.risk_level)}
            </div>
            <div class="muted is-size-7">${latestAnalysis.modified_files.length} files · ${latestAnalysis.impacted_symbols.length} impacted symbols · ${latestAnalysis.impacted_routes.length} routes · ${latestAnalysis.recommended_tests.length} tests · ${latestAnalysis.coverage_gaps.length} gaps · ${latestAnalysis.architecture_violations.length} violations</div>
          </div>
          <div class="ops-grid">
            <div>
              <h4 class="mb-2">Explainable Risk Breakdown</h4>
              ${latestAnalysis.risk_breakdown.map(f => `
                <div class="diff-row">
                  <div style="width:100%">
                    <div class="is-flex is-justify-content-space-between"><strong>${escapeHtml(f.factor)}</strong><span>${f.points}/${f.max_points} pts</span></div>
                    <div class="muted is-size-7">${escapeHtml(f.explanation)}</div>
                    <div class="meter-track"><div class="meter-fill" style="width:${f.max_points ? Math.round(100 * f.points / f.max_points) : 0}%;background:${f.points > f.max_points * 0.6 ? '#fb7185' : '#38bdf8'}"></div></div>
                  </div>
                </div>
              `).join('')}
            </div>
            <div>
              <h4 class="mb-2">Impacted Symbols &amp; Coverage Gaps</h4>
              ${latestAnalysis.impacted_symbols.slice(0, 8).map(s => `
                <div class="diff-row">
                  <div>
                    <strong>${escapeHtml(s.qualified_name)}</strong> <span class="muted is-size-7">(${s.direct_callers} callers)</span>
                    <div class="muted is-size-7"><code>${escapeHtml(s.path)}:${s.start_line}-${s.end_line}</code></div>
                  </div>
                  <div class="buttons are-small mb-0">
                    <button type="button" class="button is-small is-light gh-graph-sym-btn" data-symbol="${escapeHtml(s.symbol_id)}">Graph</button>
                    <button type="button" class="button is-small is-light gh-open-file-btn" data-path="${escapeHtml(s.path)}" data-commit="${escapeHtml(latestAnalysis.head_commit)}" data-start="${s.start_line}" data-end="${s.end_line}">File</button>
                  </div>
                </div>
              `).join('') || '<div class="muted is-size-7 mb-2">No overlapping indexed symbols in diff hunks.</div>'}
              ${latestAnalysis.coverage_gaps.slice(0, 5).map(g => `
                <div class="diff-row">
                  <div><span class="tag is-warning is-light">Gap</span> <strong>${escapeHtml(g.qualified_name)}</strong><div class="muted is-size-7">${escapeHtml(g.reason)}</div></div>
                </div>
              `).join('')}
              ${latestAnalysis.architecture_violations.slice(0, 5).map(v => `
                <div class="diff-row">
                  <div>${badge(v.severity)} <strong>${escapeHtml(v.rule_name)}</strong>: ${escapeHtml(v.source_symbol)} → ${escapeHtml(v.target)}</div>
                </div>
              `).join('')}
            </div>
          </div>
        </div>
      ` : ''}

      <div class="ops-card mt-4">
        <h4>Branches (${branches.length}), Commits (${commits.length}), Issues (${issues.length}) &amp; Releases (${releases.length})</h4>
        <div class="ops-grid">
          <div>
            ${branches.map(b => `<div class="diff-row"><div><strong>${escapeHtml(b.name)}</strong> ${b.is_default ? '<span class="tag is-info is-light">default</span>' : ''}</div><code>${escapeHtml(b.head_sha.slice(0, 10))}</code></div>`).join('') || '<div class="muted is-size-7">Click "Sync Git metadata" to populate local or GitHub branches.</div>'}
            ${issues.map(i => `<div class="diff-row"><div><strong>Issue #${i.number}</strong> ${escapeHtml(i.title)}</div>${badge(i.state)}</div>`).join('')}
            ${releases.map(r => `<div class="diff-row"><div><strong>Release ${escapeHtml(r.tag_name)}</strong></div><span class="tag is-info is-light">tag</span></div>`).join('')}
          </div>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead><tr><th>Commit</th><th>Author</th><th>Message</th></tr></thead>
              <tbody>
                ${commits.slice(0, 8).map(c => `<tr><td><code>${escapeHtml(c.sha.slice(0, 8))}</code></td><td class="muted">${escapeHtml(c.author_name || '—')}</td><td>${escapeHtml(c.message.split('\n')[0].slice(0, 72))}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">No commits synced yet.</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;

    $('ghRefreshBtn').addEventListener('click', loadGithubWorkspace);
    if ($('ghSyncRepoBtn')) {
      $('ghSyncRepoBtn').addEventListener('click', async () => {
        $('ghSyncRepoBtn').disabled = true;
        try {
          const summary = await request(`${api}/repositories/${repo}/github/sync`, { method: 'POST' });
          await loadGithubWorkspace();
          setStatus(`Synced ${summary.branches} branches and ${summary.commits} commits (${summary.mode}).`);
        } catch (error) { setStatus(error.message); }
        finally { if ($('ghSyncRepoBtn')) $('ghSyncRepoBtn').disabled = false; }
      });
    }
    $('prRunAnalyzeBtn').addEventListener('click', async () => {
      if (!repo) return;
      $('prRunAnalyzeBtn').disabled = true;
      try {
        const base = $('prBaseInput').value.trim() || undefined;
        const head = $('prHeadInput').value.trim() || undefined;
        const result = await request(`${api}/repositories/${repo}/pr-analyses`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ base_commit: base, head_commit: head, publish_check: true }),
        });
        await loadGithubWorkspace();
        setStatus(`PR analysis complete: Risk ${result.risk_score}/100 (${result.risk_level}), ${result.impacted_symbols.length} symbols impacted.`);
      } catch (error) { setStatus(error.message); }
      finally { if ($('prRunAnalyzeBtn')) $('prRunAnalyzeBtn').disabled = false; }
    });
    container.querySelectorAll('.pr-analyze-num-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          const result = await request(`${api}/repositories/${repo}/pr-analyses`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pr_number: Number(btn.dataset.pr), publish_check: true }),
          });
          await loadGithubWorkspace();
          setStatus(`PR #${btn.dataset.pr} analyzed: Risk ${result.risk_score}/100.`);
        } catch (error) { setStatus(error.message); }
      });
    });
    container.querySelectorAll('.gh-rerun-check-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          await request(`${api}/repositories/${repo}/check-runs/${btn.dataset.check}/rerun`, { method: 'POST' });
          await loadGithubWorkspace();
          setStatus('Check Run re-executed.');
        } catch (error) { setStatus(error.message); }
      });
    });
    $('archAddBtn').addEventListener('click', async () => {
      if (!repo) return;
      const name = $('archName').value.trim(), src = $('archSrc').value.trim(), dst = $('archDst').value.trim();
      if (!name || !src || !dst) { setStatus('Provide rule name, source glob, and forbidden target glob.'); return; }
      try {
        await request(`${api}/repositories/${repo}/architecture-rules`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, source_pattern: src, forbidden_target_pattern: dst, severity: 'warning' }),
        });
        await loadGithubWorkspace();
        setStatus(`Added architecture rule "${name}".`);
      } catch (error) { setStatus(error.message); }
    });
    container.querySelectorAll('.arch-del-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        try {
          await request(`${api}/repositories/${repo}/architecture-rules/${btn.dataset.rule}`, { method: 'DELETE' });
          await loadGithubWorkspace();
        } catch (error) { setStatus(error.message); }
      });
    });
    container.querySelectorAll('.gh-graph-sym-btn').forEach(btn => {
      btn.addEventListener('click', () => openGraphExplorer(repo, btn.dataset.symbol, btn));
    });
    container.querySelectorAll('.gh-open-file-btn').forEach(btn => {
      btn.addEventListener('click', () => openFileDrawer(repo, btn.dataset.path, btn.dataset.commit, Number(btn.dataset.start || 1), Number(btn.dataset.end || 1)));
    });
    $('ghAddInstBtn').addEventListener('click', async () => {
      const instId = Number($('ghInstId').value);
      const login = $('ghInstLogin').value.trim();
      if (!instId || !login) { setStatus('Enter both installation ID and account login.'); return; }
      try {
        await request(`${api}/github/installations`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ installation_id: instId, account_login: login }),
        });
        await loadGithubWorkspace();
        setStatus(`Registered GitHub installation ${instId} (${login}).`);
      } catch (error) { setStatus(error.message); }
    });
    $('ghSimSendBtn').addEventListener('click', async () => {
      if (!repo) return;
      const evName = $('ghSimEvent').value;
      const label = $('ghSimTitle').value.trim() || 'Phase 3 simulated event';
      let bodyPayload = {};
      if (evName === 'pull_request') {
        const nextNum = (prs.reduce((m, p) => Math.max(m, p.number), 0) || 0) + 1;
        bodyPayload = {
          action: 'opened',
          pull_request: {
            number: nextNum,
            title: label,
            state: 'open',
            user: { login: 'codemind-dev' },
            base: { ref: defaultBranch, sha: baseSha },
            head: { ref: `feat/sim-${nextNum}`, sha: headSha },
          },
        };
      } else if (evName === 'push') {
        bodyPayload = {
          ref: `refs/heads/${defaultBranch}`,
          after: headSha,
          commits: [{ id: headSha, message: label, author: { name: 'CodeMind Simulator', email: 'sim@codemind.local' } }],
        };
      } else if (evName === 'issues') {
        const nextNum = (issues.reduce((m, i) => Math.max(m, i.number), 0) || 0) + 1;
        bodyPayload = {
          action: 'opened',
          issue: { number: nextNum, title: label, state: 'open', user: { login: 'codemind-dev' }, labels: [{ name: 'triage' }] },
        };
      } else if (evName === 'release') {
        const tag = label.startsWith('v') ? label.split(' ')[0] : `v0.3.${releases.length + 1}`;
        bodyPayload = {
          action: 'published',
          release: { tag_name: tag, name: label, target_commitish: defaultBranch },
        };
      }
      try {
        await request(`${api}/github/simulator/webhook`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ event_name: evName, repository_id: repo, action: bodyPayload.action, payload: bodyPayload }),
        });
        setTimeout(() => loadGithubWorkspace(), 250);
        setStatus(`Simulated ${evName} webhook delivered.`);
      } catch (error) { setStatus(error.message); }
    });
    setStatus('GitHub Intelligence workspace ready.');
  } catch (error) {
    container.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
    setStatus(error.message);
  }
}

function renderEngineeringShell() {
  loadEngineeringWorkspace();
}

async function loadEngineeringWorkspace() {
  const container = $('workspaceEngineering');
  const repo = $('repository').value;
  if (!repo) {
    container.innerHTML = '<div class="empty-state">Select an indexed repository to inspect engineering health, hotspots, CODEOWNERS, and API contracts.</div>';
    return;
  }
  setStatus('Loading Engineering Intelligence hotspots, tech debt, CODEOWNERS, and contract drift…');
  try {
    const [snap, rules, cicd] = await Promise.all([
      request(`${api}/repositories/${repo}/engineering/latest`),
      request(`${api}/repositories/${repo}/engineering/codeowners`).catch(() => []),
      request(`${api}/repositories/${repo}/cicd/intelligence`).catch(() => null),
    ]);
    const s = snap.summary || {};
    const badge = sev => {
      const cls = ['high', 'failure', 'removed_endpoint', 'new'].includes(sev)
        ? 'is-danger'
        : (['medium', 'warning', 'signature_changed'].includes(sev) ? 'is-warning' : 'is-light');
      return `<span class="tag ${cls} is-light">${escapeHtml(sev)}</span>`;
    };

    container.innerHTML = `
      <div class="feature-header">
        <div class="meta">
          <span class="tag is-primary is-light">Engineering Intelligence</span>
          <span class="tag is-light">commit <code>${escapeHtml(snap.commit_hash.slice(0, 7))}</code></span>
          <span class="muted is-size-7">${s.commits_scanned || 0} commits (${s.bugfix_commits_scanned || 0} bugfixes) · ${s.tech_debt_items || 0} debt signals · ${s.codeowners_rules || 0} CODEOWNERS rules · ${s.ownership_gaps || 0} unowned files</span>
        </div>
        <div class="buttons are-small mb-0">
          <button type="button" class="button is-primary" id="engRunAnalyzeBtn">Analyze engineering health</button>
          <button type="button" class="button is-light" id="engOpenXray">X-Ray</button>
          <button type="button" class="button is-light" id="engOpenDiff">Time Machine</button>
        </div>
      </div>

      <div class="ops-grid">
        <div class="ops-card">
          <h4>Change &amp; Bug-Fix Hotspots (${snap.hotspots.length})</h4>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead><tr><th>File</th><th>Churn</th><th>Bugfixes</th><th>Owners</th><th></th></tr></thead>
              <tbody>
                ${snap.hotspots.slice(0, 12).map(h => `
                  <tr>
                    <td><strong>${escapeHtml(h.path)}</strong><div class="muted is-size-7">${h.symbol_count} symbols · ${h.author_count} author(s)</div></td>
                    <td>${h.change_count}</td>
                    <td>${h.bugfix_commits ? `<span class="tag is-danger is-light">${h.bugfix_commits}</span>` : '0'}</td>
                    <td class="muted">${h.owners?.length ? h.owners.map(escapeHtml).join(', ') : '<span class="tag is-warning is-light">unowned</span>'}</td>
                    <td><button type="button" class="button is-small is-light eng-file-btn" data-path="${escapeHtml(h.path)}">File</button></td>
                  </tr>
                `).join('') || '<tr><td colspan="5" class="muted">No indexed files found.</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>

        <div class="ops-card">
          <h4>Technical Debt Signals (${snap.tech_debt.length})</h4>
          ${snap.tech_debt.slice(0, 12).map(d => `
            <div class="diff-row">
              <div>
                ${badge(d.severity)} <strong>${escapeHtml(d.category)}</strong>
                <div class="muted is-size-7">${escapeHtml(d.title)}</div>
              </div>
              <div class="buttons are-small mb-0">
                ${d.symbol_id ? `<button type="button" class="button is-small is-light eng-graph-btn" data-symbol="${escapeHtml(d.symbol_id)}">Graph</button>` : ''}
                <button type="button" class="button is-small is-light eng-file-btn" data-path="${escapeHtml(d.path)}" data-start="${d.start_line}" data-end="${d.end_line}">File</button>
              </div>
            </div>
          `).join('') || '<div class="muted is-size-7">No technical debt thresholds exceeded.</div>'}
        </div>

        <div class="ops-card">
          <h4>CODEOWNERS (${rules.length}) &amp; Ownership Gaps (${snap.ownership_gaps.length})</h4>
          <div class="diff-row-group mb-3">
            <div class="field" style="flex:1"><label class="label is-small" for="engCodeownersInput">Apply CODEOWNERS rules (optional override)</label><div class="control"><input class="input is-small" id="engCodeownersInput" placeholder="e.g. src/codemind/codeintel/* @core-arch"></div></div>
            <button type="button" class="button is-small is-primary" id="engSyncOwnersBtn">Sync CODEOWNERS</button>
          </div>
          ${rules.map(r => `
            <div class="diff-row">
              <div><code>${escapeHtml(r.pattern)}</code> <span class="muted is-size-7">(${escapeHtml(r.source_path)}:${r.line_number})</span></div>
              <div>${r.owners.map(o => `<span class="tag is-info is-light">${escapeHtml(o)}</span>`).join(' ')}</div>
            </div>
          `).join('') || '<div class="muted is-size-7 mb-2">No CODEOWNERS file found; paste a rule line above to test ownership mapping.</div>'}
          ${snap.ownership_gaps.slice(0, 6).map(g => `
            <div class="diff-row">
              <div><strong>${escapeHtml(g.path)}</strong> <span class="muted is-size-7">${escapeHtml(g.reason)}</span></div>
              <span class="tag is-warning is-light">unowned</span>
            </div>
          `).join('')}
        </div>

        <div class="ops-card">
          <h4>Architecture Drift (${snap.architecture_drift.length}) &amp; API Contracts (${snap.contract_changes.length})</h4>
          ${snap.architecture_drift.map(v => `
            <div class="diff-row">
              <div>${badge(v.drift_status)} <strong>${escapeHtml(v.rule_name)}</strong><div class="muted is-size-7">${escapeHtml(v.source_symbol)} → ${escapeHtml(v.target)}</div></div>
              <button type="button" class="button is-small is-light eng-file-btn" data-path="${escapeHtml(v.source_path)}" data-start="${v.start_line}" data-end="${v.end_line}">File</button>
            </div>
          `).join('') || '<div class="muted is-size-7 mb-2">Zero active architecture boundary drift detected.</div>'}
          ${snap.contract_changes.map(c => `
            <div class="diff-row">
              <div>${badge(c.change_type)} <strong>${escapeHtml(c.method)} ${escapeHtml(c.route)}</strong><div class="muted is-size-7">${escapeHtml(c.handler)} (${escapeHtml(c.signature)})</div></div>
              ${c.breaking ? '<span class="tag is-danger is-light">breaking</span>' : '<span class="tag is-success is-light">additive</span>'}
            </div>
          `).join('') || '<div class="muted is-size-7">No API contract diffs computed (run compare across two commits via API/Time Machine).</div>'}
        </div>
      </div>

      ${cicd ? `
        <div class="ops-card mt-4">
          <div class="feature-header mb-3">
            <div class="meta">
              <span class="tag is-info is-light">CI/CD Intelligence</span>
              <span class="muted is-size-7">${cicd.workflows.length} workflow(s) · ${cicd.runs.length} run(s) · ${cicd.failure_correlations.length} failure correlation(s) · ${cicd.flaky_candidates.length} flaky candidate(s)</span>
            </div>
            <div class="buttons are-small mb-0">
              <button type="button" class="button is-small is-primary" id="cicdSyncBtn">Sync Workflows &amp; Runs</button>
              <button type="button" class="button is-small is-warning is-light" id="cicdSimFailBtn">Simulate Flaky / Failure Run</button>
            </div>
          </div>
          <div class="ops-grid">
            <div>
              <h4 class="mb-2">GitHub Actions Workflows (${cicd.workflows.length}) &amp; Runs (${cicd.runs.length})</h4>
              ${cicd.workflows.map(w => `
                <div class="diff-row">
                  <div><strong>${escapeHtml(w.name)}</strong> <code>${escapeHtml(w.path)}</code><div class="muted is-size-7">triggers: ${w.triggers.map(escapeHtml).join(', ') || 'manual'} · ${w.jobs.length} job(s)</div></div>
                </div>
              `).join('') || '<div class="muted is-size-7 mb-2">No `.github/workflows/*.yml` files detected at this commit.</div>'}
              ${cicd.runs.slice(0, 6).map(r => `
                <div class="diff-row">
                  <div><strong>${escapeHtml(r.workflow_name)}</strong> <code>${escapeHtml((r.head_sha || '').slice(0, 7))}</code></div>
                  ${badge(r.conclusion || r.status)}
                </div>
              `).join('')}
            </div>
            <div>
              <h4 class="mb-2">Failure Correlations, Flaky Radar &amp; Targeted Tests</h4>
              ${cicd.failure_correlations.map(fc => `
                <div class="diff-row">
                  <div><span class="tag is-danger is-light">Failure</span> <strong>${escapeHtml(fc.workflow_name)}</strong> (${escapeHtml((fc.head_sha || '').slice(0, 7))})<div class="muted is-size-7">${escapeHtml(fc.reason)}</div></div>
                </div>
              `).join('')}
              ${cicd.flaky_candidates.map(fl => `
                <div class="diff-row">
                  <div><span class="tag is-warning is-light">Flaky</span> <strong>${escapeHtml(fl.workflow_name)}</strong><div class="muted is-size-7">${escapeHtml(fl.reason)}</div></div>
                </div>
              `).join('')}
              ${cicd.targeted_commands.map(cmd => `
                <div class="diff-row"><div><code>${escapeHtml(cmd)}</code></div><span class="tag is-info is-light">recommended</span></div>
              `).join('') || '<div class="muted is-size-7">Sync workflows or simulate a run to correlate failures with changed files.</div>'}
            </div>
          </div>
        </div>
      ` : ''}
    `;

    $('engOpenXray').addEventListener('click', () => loadXray());
    $('engOpenDiff').addEventListener('click', () => loadTimeMachine());
    $('engRunAnalyzeBtn').addEventListener('click', async () => {
      $('engRunAnalyzeBtn').disabled = true;
      try {
        await request(`${api}/repositories/${repo}/engineering/analyze`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ max_commits: 100 }),
        });
        await loadEngineeringWorkspace();
        setStatus('Engineering intelligence snapshot refreshed.');
      } catch (error) { setStatus(error.message); }
      finally { if ($('engRunAnalyzeBtn')) $('engRunAnalyzeBtn').disabled = false; }
    });
    $('engSyncOwnersBtn').addEventListener('click', async () => {
      const content = $('engCodeownersInput').value.trim();
      try {
        await request(`${api}/repositories/${repo}/engineering/codeowners`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(content ? { content } : {}),
        });
        await request(`${api}/repositories/${repo}/engineering/analyze`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ max_commits: 100 }),
        });
        await loadEngineeringWorkspace();
        setStatus('CODEOWNERS rules updated and ownership coverage re-evaluated.');
      } catch (error) { setStatus(error.message); }
    });
    container.querySelectorAll('.eng-file-btn').forEach(btn => {
      btn.addEventListener('click', () => openFileDrawer(repo, btn.dataset.path, snap.commit_hash, Number(btn.dataset.start || 1), Number(btn.dataset.end || 1)));
    });
    container.querySelectorAll('.eng-graph-btn').forEach(btn => {
      btn.addEventListener('click', () => openGraphExplorer(repo, btn.dataset.symbol, btn));
    });
    if ($('cicdSyncBtn')) {
      $('cicdSyncBtn').addEventListener('click', async () => {
        try {
          const res = await request(`${api}/repositories/${repo}/cicd/sync`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({}),
          });
          await loadEngineeringWorkspace();
          setStatus(`Synced ${res.workflows_synced} workflow(s) and ${res.runs_synced} run(s).`);
        } catch (error) { setStatus(error.message); }
      });
    }
    if ($('cicdSimFailBtn')) {
      $('cicdSimFailBtn').addEventListener('click', async () => {
        const baseId = Math.floor(Date.now() / 1000);
        try {
          await request(`${api}/repositories/${repo}/cicd/sync`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              explicit_runs: [
                { id: baseId, name: 'CI', head_branch: 'main', head_sha: snap.commit_hash, status: 'completed', conclusion: 'failure', failed_jobs: [{ job_name: 'pytest', failed_steps: ['Run unit tests'] }] },
                { id: baseId + 1, name: 'CI', head_branch: 'main', head_sha: snap.commit_hash, status: 'completed', conclusion: 'success' },
              ],
            }),
          });
          await loadEngineeringWorkspace();
          setStatus('Correlated failure & flaky workflow runs at current commit.');
        } catch (error) { setStatus(error.message); }
      });
    }
    setStatus(`Engineering Intelligence ready (${s.commits_scanned || 0} commits mined, ${s.tech_debt_items || 0} tech debt items).`);
  } catch (error) {
    container.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
    setStatus(error.message);
  }
}

async function renderInvestigationsWorkspace(selectedInv = null) {
  const container = $('workspaceInvestigations');
  const repo = $('repository').value;
  let history = [];
  if (repo) {
    try { history = await request(`${api}/repositories/${repo}/ai-investigations`); } catch {}
  }
  const active = selectedInv || history[0] || null;

  const renderInvBody = inv => {
    if (!inv) return '<div class="empty-state mt-3">Run an investigation above to trace symbols, callers, and validated commit-pinned evidence.</div>';
    const badgeCls = inv.status === 'completed' ? 'is-success' : 'is-warning';
    return `
      <div class="ops-card mt-4">
        <div class="feature-header mb-3">
          <div class="meta">
            <span class="tag ${badgeCls} is-light">${escapeHtml(inv.status)}</span>
            <span class="tag is-info is-light">${escapeHtml(inv.mode)}</span>
            <span class="tag is-light">${escapeHtml(inv.provider_used)}${inv.model_name ? ` (${escapeHtml(inv.model_name)})` : ''}</span>
            <span class="muted is-size-7">commit <code>${escapeHtml(inv.commit_hash.slice(0, 7))}</code></span>
          </div>
          <span class="muted is-size-7">${inv.citations.length} validated citation(s)</span>
        </div>
        <p class="mb-3"><strong>${escapeHtml(inv.question)}</strong><br><span class="muted">${escapeHtml(inv.summary)}</span></p>

        <div class="ops-grid">
          <div>
            <h4>Verified Facts (${inv.verified_facts.length})</h4>
            ${inv.verified_facts.map(f => `
              <div class="diff-row">
                <div>
                  <span class="tag is-success is-light">Verified</span> ${escapeHtml(f.claim)}
                  <div class="buttons are-small mt-1 mb-0">
                    ${(f.citation_indices || []).map(idx => {
                      const c = inv.citations[idx];
                      return c ? `<button type="button" class="button is-small is-light inv-cit-btn" data-path="${escapeHtml(c.path)}" data-commit="${escapeHtml(c.commit_hash)}" data-start="${c.start_line}" data-end="${c.end_line}">${escapeHtml(c.path)}:${c.start_line}-${c.end_line}</button>` : '';
                    }).join('')}
                  </div>
                </div>
              </div>
            `).join('') || '<div class="muted is-size-7 mb-2">No verified facts for this query.</div>'}

            <h4 class="mt-3">Inferences (${inv.inferences.length}) &amp; Hypotheses (${inv.hypotheses.length})</h4>
            ${inv.inferences.map(inf => `<div class="diff-row"><div><span class="tag is-info is-light">Inference</span> ${escapeHtml(inf.statement)} <span class="muted is-size-7">(${escapeHtml(inf.basis || '')})</span></div></div>`).join('')}
            ${inv.hypotheses.map(hyp => `<div class="diff-row"><div><span class="tag is-warning is-light">${escapeHtml(hyp.confidence || 'Hypothesis')}</span> ${escapeHtml(hyp.statement)}</div></div>`).join('')}
            ${(!inv.inferences.length && !inv.hypotheses.length) ? '<div class="muted is-size-7">None recorded.</div>' : ''}
          </div>

          <div>
            <h4>Reasoning Steps (${inv.steps.length}) &amp; Recommended Tests (${inv.recommended_tests.length})</h4>
            ${inv.steps.map(st => `
              <div class="diff-row">
                <div><strong>Step ${st.step}: ${escapeHtml(st.tool)}</strong><div class="muted is-size-7">${escapeHtml(st.detail)}</div></div>
              </div>
            `).join('')}
            ${inv.recommended_tests.map(t => `
              <div class="diff-row">
                <div><strong>${escapeHtml(t.name)}</strong> <span class="muted is-size-7">${escapeHtml(t.reason)}</span></div>
                <button type="button" class="button is-small is-light inv-cit-btn" data-path="${escapeHtml(t.path)}" data-commit="${escapeHtml(inv.commit_hash)}" data-start="${t.start_line}" data-end="${t.end_line}">Test</button>
              </div>
            `).join('')}
            ${inv.limitations.length ? `<div class="mt-3 muted is-size-7"><strong>Limitations:</strong> ${inv.limitations.map(escapeHtml).join(' · ')}</div>` : ''}
          </div>
        </div>

        ${inv.citations.length ? `
          <div class="mt-3">
            <h4>Validated Evidence Citations (${inv.citations.length})</h4>
            <div class="evidence-list mt-2">
              ${inv.citations.map(c => `
                <div class="evidence-card">
                  <div class="evidence-head">
                    <strong>${escapeHtml(c.qualified_name || c.path)}</strong>
                    <div class="buttons are-small mb-0">
                      ${c.symbol_id ? `<button type="button" class="button is-small is-light inv-graph-btn" data-symbol="${escapeHtml(c.symbol_id)}">Graph</button>` : ''}
                      <button type="button" class="button is-small is-light inv-cit-btn" data-path="${escapeHtml(c.path)}" data-commit="${escapeHtml(c.commit_hash)}" data-start="${c.start_line}" data-end="${c.end_line}">File ${escapeHtml(c.path)}:${c.start_line}-${c.end_line}</button>
                    </div>
                  </div>
                  <pre class="code-snippet">${escapeHtml((c.excerpt || '').slice(0, 500))}</pre>
                </div>
              `).join('')}
            </div>
          </div>
        ` : ''}
      </div>
    `;
  };

  container.innerHTML = `
    <div class="feature-header">
      <div class="meta">
        <span class="tag is-primary is-light">AI Investigations</span>
        <span class="muted is-size-7">Bounded multi-step agent · Ollama + deterministic fallback · verified facts vs hypotheses</span>
      </div>
      <span class="muted is-size-7">${history.length} saved investigation(s)</span>
    </div>
    <div class="query-bar">
      <input class="input" id="invQuery" placeholder="Ask bug, architecture, impact, or test questions (e.g. Who calls _validate_source?)..." aria-label="Investigation question">
      <div class="cm-select" style="min-width: 145px;">
        <select id="invIntent" aria-label="Investigation mode">
          <option value="auto">Auto mode</option>
          <option value="bug">Bug triage</option>
          <option value="architecture">Architecture</option>
          <option value="tests">Test recs</option>
          <option value="impact">Impact</option>
          <option value="callers">Callers</option>
        </select>
      </div>
      <div class="cm-select" style="min-width: 155px;">
        <select id="invProvider" aria-label="LLM provider">
          <option value="auto">Provider: Auto</option>
          <option value="deterministic">Deterministic</option>
          <option value="ollama">Local Ollama</option>
        </select>
      </div>
      <div class="query-actions">
        <button type="button" class="button is-primary" id="invRunBtn">Run AI Investigation</button>
      </div>
    </div>
    ${history.length > 1 ? `
      <div class="buttons are-small mt-2 mb-0">
        ${history.slice(0, 5).map(h => `<button type="button" class="button is-small is-light inv-hist-btn" data-id="${h.id}">${escapeHtml(h.question.slice(0, 42))}</button>`).join('')}
      </div>
    ` : ''}
    <div id="invDedicatedResult">${renderInvBody(active)}</div>
  `;

  const wireEvidenceButtons = () => {
    container.querySelectorAll('.inv-cit-btn').forEach(btn => {
      btn.addEventListener('click', () => openFileDrawer(repo, btn.dataset.path, btn.dataset.commit, Number(btn.dataset.start || 1), Number(btn.dataset.end || 1)));
    });
    container.querySelectorAll('.inv-graph-btn').forEach(btn => {
      btn.addEventListener('click', () => openGraphExplorer(repo, btn.dataset.symbol, btn));
    });
    container.querySelectorAll('.inv-hist-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const picked = history.find(h => h.id === btn.dataset.id);
        if (picked) renderInvestigationsWorkspace(picked);
      });
    });
  };
  wireEvidenceButtons();

  $('invRunBtn').addEventListener('click', async () => {
    const q = $('invQuery').value.trim();
    if (!repo || q.length < 3) { setStatus('Choose a repository and enter a question of at least three characters.'); return; }
    $('invRunBtn').disabled = true;
    setStatus('Running bounded multi-step investigation…');
    try {
      const inv = await request(`${api}/repositories/${repo}/ai-investigations`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q, mode: $('invIntent').value, provider: $('invProvider').value }),
      });
      await renderInvestigationsWorkspace(inv);
      setStatus(`Investigation ${inv.status}: ${inv.verified_facts.length} verified fact(s), ${inv.citations.length} citation(s).`);
    } catch (error) { setStatus(error.message); }
    finally { if ($('invRunBtn')) $('invRunBtn').disabled = false; }
  });
}

function renderSecurityShell() {
  loadSecurityWorkspace();
}

async function loadSecurityWorkspace() {
  const container = $('workspaceSecurity');
  const repo = $('repository').value;
  if (!repo) {
    container.innerHTML = '<div class="empty-state">Select an indexed repository to scan dependency manifests and vulnerability reachability.</div>';
    return;
  }
  setStatus('Loading dependency manifests and reachability analysis…');
  try {
    const data = await request(`${api}/repositories/${repo}/security/overview`);
    const s = data.summary || {};
    const reachBadge = st => {
      const cls = st === 'reachable_route' || st === 'reachable_call'
        ? 'is-danger'
        : (st === 'imported_only' ? 'is-warning' : 'is-light');
      return `<span class="tag ${cls} is-light">${escapeHtml(st)}</span>`;
    };

    container.innerHTML = `
      <div class="feature-header">
        <div class="meta">
          <span class="tag is-danger is-light">Security &amp; Dependencies</span>
          <span class="tag is-light">commit <code>${escapeHtml(data.commit_hash.slice(0, 7))}</code></span>
          <span class="muted is-size-7">${s.manifests || 0} manifest(s) · ${s.dependencies || 0} dependencies · ${s.vulnerabilities || 0} advisories (${s.reachable_exposure || 0} reachable) · OSV: ${escapeHtml(data.osv_status)}</span>
        </div>
        <div class="buttons are-small mb-0">
          <button type="button" class="button is-primary" id="secScanOsvBtn">Scan Manifests &amp; OSV</button>
          <button type="button" class="button is-light" id="secRefreshBtn">Refresh</button>
        </div>
      </div>

      <div class="ops-grid">
        <div class="ops-card">
          <h4>Dependency Inventory (${data.dependencies.length})</h4>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead><tr><th>Package</th><th>Ecosystem</th><th>Spec</th><th>Manifest</th></tr></thead>
              <tbody>
                ${data.dependencies.map(d => `
                  <tr>
                    <td><strong>${escapeHtml(d.package_name)}</strong></td>
                    <td><span class="tag is-info is-light">${escapeHtml(d.ecosystem)}</span></td>
                    <td><code>${escapeHtml(d.version_spec || d.resolved_version || '*')}</code></td>
                    <td class="muted">${escapeHtml(d.manifest_path)}</td>
                  </tr>
                `).join('') || '<tr><td colspan="4" class="muted">No supported manifests (pyproject.toml, requirements.txt, package.json, go.mod, pom.xml) found.</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>

        <div class="ops-card">
          <h4>Vulnerability Reachability (${data.vulnerabilities.length})</h4>
          <p class="muted is-size-7 mb-2">Check real OSV advisories or trace call-graph reachability for any package in this repo:</p>
          <div class="diff-row-group mb-3">
            <div class="field"><label class="label is-small" for="secTestPkg">Package</label><div class="control"><input class="input is-small" id="secTestPkg" placeholder="e.g. fastapi"></div></div>
            <div class="field"><label class="label is-small" for="secTestAdv">Advisory ID</label><div class="control"><input class="input is-small" id="secTestAdv" placeholder="CVE-2026-0001"></div></div>
            <button type="button" class="button is-small is-warning" id="secSimAdvBtn">Trace exposure</button>
          </div>
          ${data.vulnerabilities.map(v => `
            <div class="diff-row">
              <div>
                ${reachBadge(v.reachability_status)} <strong>${escapeHtml(v.advisory_id)}</strong> · ${escapeHtml(v.package_name)} <span class="tag is-light">${escapeHtml(v.severity)}</span>
                <div class="muted is-size-7">${escapeHtml(v.summary || 'Advisory matched')}</div>
                ${(v.reachability_paths || []).slice(0, 3).map(p => `
                  <div class="muted is-size-7"><code>${escapeHtml(p.path)}:${p.line}</code> — ${escapeHtml(p.evidence)}</div>
                `).join('')}
              </div>
              ${v.reachability_paths?.[0]?.path ? `<button type="button" class="button is-small is-light sec-file-btn" data-path="${escapeHtml(v.reachability_paths[0].path)}" data-line="${v.reachability_paths[0].line || 1}">File</button>` : ''}
            </div>
          `).join('') || '<div class="muted is-size-7">No advisories matched. Click "Scan Manifests &amp; OSV" or test a package above to trace import/route reachability.</div>'}
        </div>
      </div>
    `;

    $('secRefreshBtn').addEventListener('click', loadSecurityWorkspace);
    $('secScanOsvBtn').addEventListener('click', async () => {
      $('secScanOsvBtn').disabled = true;
      setStatus('Scanning repository manifests and querying OSV.dev advisories…');
      try {
        const res = await request(`${api}/repositories/${repo}/security/scan`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ query_osv: true }),
        });
        await loadSecurityWorkspace();
        setStatus(`Security scan finished: ${res.summary.dependencies} deps, ${res.summary.vulnerabilities} advisories (${res.osv_status}).`);
      } catch (error) { setStatus(error.message); }
      finally { if ($('secScanOsvBtn')) $('secScanOsvBtn').disabled = false; }
    });
    $('secSimAdvBtn').addEventListener('click', async () => {
      const pkg = $('secTestPkg').value.trim();
      const advId = $('secTestAdv').value.trim() || 'TRACE-CHECK-001';
      if (!pkg) { setStatus('Enter a package name to trace reachability.'); return; }
      try {
        await request(`${api}/repositories/${repo}/security/scan`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            query_osv: false,
            explicit_advisories: [{
              advisory_id: advId,
              ecosystem: 'PyPI',
              package_name: pkg,
              severity: 'high',
              summary: `Graph reachability check for ${pkg}`,
            }],
          }),
        });
        await loadSecurityWorkspace();
        setStatus(`Reachability traced for ${pkg} (${advId}).`);
      } catch (error) { setStatus(error.message); }
    });
    container.querySelectorAll('.sec-file-btn').forEach(btn => {
      btn.addEventListener('click', () => openFileDrawer(repo, btn.dataset.path, data.commit_hash, Number(btn.dataset.line || 1), Number(btn.dataset.line || 1)));
    });
    setStatus(`Security & Dependencies ready (${s.dependencies || 0} dependencies indexed).`);
  } catch (error) {
    container.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
    setStatus(error.message);
  }
}

async function loadPlatformOperations() {
  const container = $('workspacePlatform');
  const repo = $('repository').value;
  setStatus('Loading platform jobs, outbox, permissions, and audit stream…');
  try {
    const [me, orgs, jobs, outbox, audit, perms] = await Promise.all([
      request(`${api}/me`),
      request(`${api}/organizations`),
      request(`${api}/jobs?limit=25`),
      request(`${api}/outbox?limit=25`),
      request(`${api}/audit-events?limit=25`),
      repo ? request(`${api}/repositories/${repo}/permissions`) : Promise.resolve([]),
    ]);

    const badge = state => {
      const cls = state === 'succeeded' || state === 'ready' ? 'is-success' : (state === 'failed' || state === 'denied' ? 'is-danger' : (state === 'running' || state === 'retryable' ? 'is-warning' : 'is-light'));
      return `<span class="tag ${cls} is-light">${escapeHtml(state)}</span>`;
    };

    container.innerHTML = `
      <div class="feature-header">
        <div class="meta">
          <span class="tag is-primary is-light">Platform Operations</span>
          <span class="tag is-light">Actor: ${escapeHtml(me.user.issuer_subject)}</span>
          <span class="tag is-light">Auth: ${escapeHtml(me.auth_mode)}${me.dev_bypass ? ' (dev-bypass)' : ''}</span>
          <span class="tag is-light">Orgs: ${orgs.length}</span>
        </div>
        <button type="button" class="button is-small is-light" id="opsRefresh">Refresh telemetry</button>
      </div>

      <div class="ops-grid">
        <div class="ops-card">
          <h4>Durable Background Jobs (${jobs.length})</h4>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead><tr><th>Type</th><th>State</th><th>Attempts</th><th>Worker</th><th>Action</th></tr></thead>
              <tbody>
                ${jobs.map(j => `
                  <tr>
                    <td><strong>${escapeHtml(j.job_type)}</strong><div class="muted is-size-7">${escapeHtml(j.id.slice(0, 8))}</div></td>
                    <td>${badge(j.state)}</td>
                    <td>${j.attempts}/${j.max_attempts}</td>
                    <td class="muted">${escapeHtml(j.locked_by || '—')}</td>
                    <td>${j.state === 'failed' ? `<button type="button" class="button is-small is-light ops-retry-btn" data-job="${escapeHtml(j.id)}">Retry</button>` : '—'}</td>
                  </tr>
                `).join('') || '<tr><td colspan="5" class="muted">No background jobs recorded yet.</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>

        <div class="ops-card">
          <h4>Derived Index Outbox (${outbox.length})</h4>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead><tr><th>Adapter</th><th>State</th><th>Attempts</th><th>Ingestion</th></tr></thead>
              <tbody>
                ${outbox.map(o => `
                  <tr>
                    <td><strong>${escapeHtml(o.adapter)}</strong></td>
                    <td>${badge(o.state)}</td>
                    <td>${o.attempts}</td>
                    <td class="muted">${escapeHtml(o.ingestion_id.slice(0, 8))}</td>
                  </tr>
                `).join('') || '<tr><td colspan="4" class="muted">No outbox writes recorded yet.</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>

        <div class="ops-card">
          <h4>Organizations &amp; Repository Permissions</h4>
          <div class="diff-row-group mb-3">
            <div class="field"><label class="label is-small" for="newOrgSlug">Org slug</label><div class="control"><input class="input is-small" id="newOrgSlug" placeholder="e.g. platform-eng"></div></div>
            <div class="field"><label class="label is-small" for="newOrgName">Org name</label><div class="control"><input class="input is-small" id="newOrgName" placeholder="Platform Engineering"></div></div>
            <button type="button" class="button is-small is-primary" id="createOrgBtn">Create org</button>
          </div>
          <div class="muted is-size-7 mb-2">Active repo ACL entries (${perms.length}):</div>
          ${perms.map(p => `<div class="diff-row"><div><strong>${escapeHtml(p.principal_type)}</strong>: ${escapeHtml(p.principal_id.slice(0, 12))}</div><span class="tag is-info is-light">${escapeHtml(p.role)}</span></div>`).join('') || '<div class="muted is-size-7">Legacy local-default ownership (no explicit ACL rows).</div>'}
        </div>

        <div class="ops-card">
          <h4>Audit Events (${audit.length})</h4>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead><tr><th>Action</th><th>Actor</th><th>Outcome</th><th>Resource</th></tr></thead>
              <tbody>
                ${audit.map(a => `
                  <tr>
                    <td><strong>${escapeHtml(a.action)}</strong></td>
                    <td class="muted">${escapeHtml(a.actor_id || 'system')}</td>
                    <td>${badge(a.outcome)}</td>
                    <td class="muted">${escapeHtml(a.resource_type)} ${(a.resource_id || '').slice(0, 8)}</td>
                  </tr>
                `).join('') || '<tr><td colspan="4" class="muted">No audit events recorded yet.</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;

    $('opsRefresh').addEventListener('click', loadPlatformOperations);
    container.querySelectorAll('.ops-retry-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          await request(`${api}/jobs/${btn.dataset.job}/retry`, { method: 'POST' });
          await loadPlatformOperations();
        } catch (error) { setStatus(error.message); }
      });
    });
    $('createOrgBtn').addEventListener('click', async () => {
      const slug = $('newOrgSlug').value.trim(), name = $('newOrgName').value.trim();
      if (!slug || !name) { setStatus('Provide both org slug and name.'); return; }
      try {
        await request(`${api}/organizations`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ slug, name }) });
        await loadPlatformOperations();
        setStatus(`Created organization ${slug}.`);
      } catch (error) { setStatus(error.message); }
    });
    setStatus(`Platform telemetry loaded (${jobs.length} jobs, ${outbox.length} outbox entries, ${audit.length} audit events).`);
  } catch (error) {
    container.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
    setStatus(error.message);
  }
}

/* --- Event Bindings --- */
$('themeToggle').addEventListener('click', () => applyTheme(isDark() ? 'light' : 'dark'));
document.querySelectorAll('.ws-tab').forEach(btn => {
  btn.addEventListener('click', () => switchWorkspace(btn.dataset.ws));
});
$('tabExplore').addEventListener('click', () => switchTab('explore'));
$('tabGraph').addEventListener('click', () => {
  switchTab('graph');
  if (!graphState.data && cachedXray?.hubs?.length) openGraphExplorer($('repository').value, cachedXray.hubs[0].symbol_id);
  else renderGraphExplorer(false);
});
$('ask').addEventListener('click', investigate);
$('search').addEventListener('click', search);
$('showTraces').addEventListener('click', loadRouteTraces);
$('showDiff').addEventListener('click', () => loadTimeMachine());
$('showXray').addEventListener('click', () => loadXray());
$('query').addEventListener('keydown', event => { if (event.key === 'Enter') investigate(); });
$('repository').addEventListener('change', () => {
  $('results').replaceChildren();
  $('investigation').hidden = true;
  graphState.data = null;
  graphState.expanded = false;
  if (activeWorkspace === 'repo') switchTab('explore');
  loadOverviewSnapshot();
  if (activeWorkspace === 'github') loadGithubWorkspace();
  else if (activeWorkspace === 'platform') loadPlatformOperations();
  else if (activeWorkspace === 'engineering') renderEngineeringShell();
  else if (activeWorkspace === 'investigations') renderInvestigationsWorkspace();
  else if (activeWorkspace === 'security') renderSecurityShell();
});

$('fileDrawerClose').addEventListener('click', closeFileDrawer);
$('fileBackdrop').addEventListener('click', closeFileDrawer);
$('fileDrawerJump').addEventListener('click', () => {
  const targetEl = $('fileDrawerBody').querySelector('.file-line.is-highlighted');
  if (targetEl) targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
});
$('openAddRepo').addEventListener('click', openAddRepoModal);
$('closeAddRepo').addEventListener('click', closeAddRepoModal);
$('addRepoBackdrop').addEventListener('click', closeAddRepoModal);
document.addEventListener('keydown', ev => {
  if (ev.key === 'Escape') {
    if (!$('fileDrawer').hidden) closeFileDrawer();
    if (!$('addRepoModal').hidden) closeAddRepoModal();
  }
});

$('addRepo').addEventListener('click', async () => {
  const button = $('addRepo'); button.disabled = true;
  try {
    const repo = await request(`${api}/repositories`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: $('repoName').value.trim(), source_type: $('sourceType').value, source: $('source').value.trim() }) });
    const job = await request(`${api}/repositories/${repo.id}/ingestions`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ref: $('ref').value.trim() || null }) });
    setStatus('Indexing repository…');
    const current = await pollIngestion(job.id);
    closeAddRepoModal();
    await loadRepositories(repo.id);
    setStatus(`Indexed ${current.files_indexed} files and ${current.symbols_indexed} symbols. Search is ready.`);
  } catch (error) { setStatus(error.message); }
  finally { button.disabled = false; }
});

$('reindex').addEventListener('click', async () => {
  const button = $('reindex'), repo = $('repository').value;
  if (!repo) { setStatus('Select a repository first.'); return; }
  button.disabled = true; setStatus('Rebuilding lexical and vector indexes for saved commits…');
  try {
    const result = await request(`${api}/repositories/${repo}/reindex`, { method: 'POST' });
    const states = result.results.map(item => `Resolved ${item.cross_file_resolved ?? 0} cross-file · OpenSearch ${item.opensearch}; Qdrant ${item.qdrant}; Neo4j ${item.neo4j}`);
    setStatus(`Processed ${result.indexed_commits} commit(s). ${states.join(' · ')}`);
    await loadOverviewSnapshot();
    if (activeWorkspace === 'platform') await loadPlatformOperations();
  } catch (error) { setStatus(error.message); }
  finally { button.disabled = false; }
});

let deleteArmed = false, deleteTimer = null;
function resetDeleteBtn() {
  deleteArmed = false;
  clearTimeout(deleteTimer);
  $('deleteRepo').textContent = 'Remove';
}
$('deleteRepo').addEventListener('click', async () => {
  const btn = $('deleteRepo'), repo = $('repository').value;
  if (!repo) { setStatus('Select a repository first.'); return; }
  if (!deleteArmed) {
    deleteArmed = true;
    btn.textContent = 'Confirm?';
    deleteTimer = setTimeout(resetDeleteBtn, 4000);
    return;
  }
  resetDeleteBtn();
  btn.disabled = true;
  try {
    await request(`${api}/repositories/${repo}`, { method: 'DELETE' });
    $('results').replaceChildren();
    $('investigation').hidden = true;
    graphState.data = null;
    graphState.expanded = false;
    switchTab('explore');
    await loadRepositories();
    setStatus('Repository removed.');
  } catch (error) { setStatus(error.message); }
  finally { btn.disabled = false; }
});

applyTheme(localStorage.getItem('codemind-theme') || 'dark');
loadRepositories().catch(error => setStatus(error.message));
