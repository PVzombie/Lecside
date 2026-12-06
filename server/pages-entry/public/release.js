// Render only validated HTTPS release links; the direct link is the one primary action.
(async () => {
  const panel = document.getElementById('download-box');
  if (!panel) return;
  try {
    const response = await fetch('release.json', {cache:'no-store'});
    if (!response.ok) return;
    const release = await response.json();
    if (release.status !== 'ready' || typeof release.version !== 'string' || !release.version.trim() || !Array.isArray(release.mirrors)) return;
    const mirrors = release.mirrors.filter(m => {
      if (!m || typeof m.url !== 'string' || typeof m.label !== 'string' || !m.label.trim()) return false;
      try { const u = new URL(m.url); return u.protocol === 'https:' && !u.username && !u.password; } catch { return false; }
    });
    if (!mirrors.length) return;
    const isDirect = m => m.label.trim() === '官网直接下载';
    const direct = mirrors.find(isDirect);
    const backups = mirrors.filter(m => !isDirect(m));
    const primary = document.getElementById('primary-download');
    const backupLink = document.getElementById('backup-link');
    const backupSection = document.getElementById('backup-downloads');
    const channelNote = document.getElementById('download-channel-note');
    const links = document.getElementById('mirror-links');
    if (direct) {
      primary.href = direct.url;
      primary.textContent = '直接下载 Windows 赛事版安装包';
    } else {
      document.getElementById('download-ready-badge').classList.remove('pill-ok');
      document.getElementById('download-ready-dot').hidden = true;
      document.getElementById('download-ready-label').textContent = '网盘提供中';
      document.getElementById('backup-description').textContent = '官网直链暂未就绪，请先通过以下网盘获取赛事版安装包。';
      // The site can offer the network-disk links even before direct hosting is ready.
      primary.href = '#backup-downloads';
      primary.textContent = '前往备用网盘下载';
      channelNote.textContent = '官网直链准备中，可先通过下方网盘下载。';
      channelNote.hidden = false;
    }
    links.replaceChildren();
    for (const m of backups) {
      const card = document.createElement('article');
      card.className = 'backup-card';
      const info = document.createElement('div');
      const label = document.createElement('strong');
      label.textContent = m.label.trim();
      info.append(label);
      if (typeof m.code === 'string' && m.code.trim()) {
        const codeLine = document.createElement('p');
        codeLine.className = 'backup-card-code';
        codeLine.append('提取码 ');
        const code = document.createElement('code');
        code.textContent = m.code.trim();
        codeLine.append(code);
        info.append(codeLine);
      }
      const a = document.createElement('a');
      a.className = 'btn-outline';
      a.href = m.url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.textContent = '打开' + m.label.trim() + ' ↗';
      a.setAttribute('aria-label','前往' + m.label.trim() + '下载（新窗口）');
      card.append(info,a);
      links.append(card);
    }
    links.dataset.count = String(backups.length);
    backupSection.hidden = !backups.length;
    backupLink.hidden = !direct || !backups.length;
    const details = [release.version, typeof release.size==='string'?release.size:''].filter(Boolean);
    document.getElementById('release-detail').textContent = details.join(' · ');
    if (typeof release.sha256==='string' && /^[a-f0-9]{64}$/i.test(release.sha256)) {
      document.getElementById('release-sha').textContent = release.sha256;
      document.getElementById('release-integrity').hidden = false;
    }
    panel.dataset.releaseState='ready';
  } catch { /* Safe default: never show a broken or stale download link. */ }
})();
