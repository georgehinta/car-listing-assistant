"use strict";

function vElement(tag, text, className) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (className) el.className = className;
  return el;
}
function vButton(text, action) {
  const button = vElement('button', text, 'secondary');
  button.type = 'button';
  button.addEventListener('click', async () => {
    button.disabled = true;
    try { await action(); }
    catch (error) { toast(error.message, "error"); }
    finally { button.disabled = false; }
  });
  return button;
}
function vLink(text, href) {
  const link = vElement('a', text); link.href = href; return link;
}
function vSelect(options, value) {
  const select = vElement('select', '', 'text');
  for (const [key, label] of options) {
    const option = vElement('option', label); option.value = key; select.append(option);
  }
  select.value = value;
  return select;
}
async function videoRoute() {
  const hash = location.hash;
  show('view-videos');
  const root = $('view-videos');
  root.replaceChildren(vElement('p', 'Loading videos…'));
  try {
    const options = await api('GET', '/api/video-options');
    const match = hash.match(/^#\/videos\/([\w-]+)$/);
    const data = await api('GET', match ? `/api/videos/${match[1]}` : '/api/videos');
    if (location.hash !== hash) return;
    root.replaceChildren();
    if (match) renderVideo(root, data, options);
    else {
      root.append(vElement('h1', 'Videos'), vElement('p', 'Videos are made after you approve an ad. Open a video to edit or save it.', 'muted'));
      const settings = vElement('section', '', 'card');
      const label = vElement('label', 'Default look for new videos');
      const select = vSelect(Object.entries(options.looks).map(([key, look]) => [key, look.label]), options.default_look);
      label.append(select);
      const periodLabel = vElement('label', 'Default payment period for new videos');
      const period = vSelect(Object.entries(options.periods).map(([key, value]) => [key, value[0]]), options.default_period);
      periodLabel.append(period);
      const soundLabel = vElement('label', 'Sound for videos (voice: Heart, music: trap beat)');
      const sound = vSelect(Object.entries(options.sounds || {}).map(([key, label]) => [key, label]), options.default_sound);
      soundLabel.append(sound);
      settings.append(label, periodLabel, soundLabel, vButton('Save defaults', async () => {
        await api('PUT', '/api/video-options', {look: select.value, period: period.value, sound: sound.value}); toast('Defaults saved');
      })); root.append(settings);
      if (!data.length) root.append(vElement('p', 'No videos yet. Approve an ad, or open an already approved ad and tap Make video.'));
      for (const video of data) {
        const card = vElement('section', '', 'card video-card');
        const link = vLink(video.title || 'Untitled', `#/videos/${video.id}`);
        if (video.poster) {
          const img = vElement('img'); img.src = `/api/videos/${video.id}/files/${video.poster}`;
          img.alt = ''; img.loading = 'lazy'; link.prepend(img);
        }
        card.append(link, vElement('p', `${video.ad_changed ? 'Ad changed · ' : ''}${video.status}${video.posted ? ' · Posted' : ''}`));
        root.append(card);
      }
      const trash = await api('GET', '/api/video-trash');
      if (location.hash !== hash) return;
      if (trash.length) root.append(vElement('h2', 'Recently deleted'));
      for (const item of trash) {
        const card = vElement('section', '', 'card');
        card.append(vElement('p', item.title || 'Untitled'), vButton('Restore', async () => {
          await api('POST', `/api/video-trash/${item.id}/restore`, {}); videoRoute();
        })); root.append(card);
      }
      if (data.some(v => v.status === 'making')) pollTimer = setTimeout(() => { if (location.hash === hash) videoRoute(); }, 5000);
    }
  } catch (error) { root.replaceChildren(vElement('p', error.message, 'error')); }
}

function renderVideo(root, video, options) {
  const base = `/api/videos/${video.id}`;
  const file = name => `${base}/files/${name}`;
  root.append(vLink('← All videos', '#/videos'), vElement('h1', video.title || 'Video'));
  if (video.ad_changed) root.append(vElement('p', 'The ad changed. Approve it again to refresh this video. Your video edits are kept.', 'warnings'));
  root.append(vElement('p', video.status === 'making' ? 'Making your video… You can leave this screen.' : video.message || video.status));
  const version = video.versions.find(v => v.number === video.current);
  if (version) {
    const player = vElement('video', '', 'video-player');
    player.controls = true; player.playsInline = true; player.preload = 'metadata';
    player.src = file(`v${version.number}.mp4`); player.poster = file(`v${version.number}.jpg`);
    const download = vLink('Download video', player.src); download.download = `car-video-v${version.number}.mp4`;
    let shareFile = null;
    fetch(player.src).then(response => response.ok ? response.blob() : null).then(blob => {
      if (blob) shareFile = new File([blob], `car-video-v${version.number}.mp4`, {type: 'video/mp4'});
    }).catch(() => {});
    root.append(player, download, vButton('Save / share to phone', async () => {
      if (shareFile && navigator.canShare && navigator.canShare({files: [shareFile]})) await navigator.share({files: [shareFile]});
      else { download.click(); toast('Open the download and use Share → Save Video.', 'info'); }
    }));
  }
  if (video.status === 'making') {
    const hash = location.hash;
    pollTimer = setTimeout(() => { if (location.hash === hash) videoRoute(); }, 4000);
    return;
  }
  const editor = vElement('section', '', 'card');
  editor.append(vElement('h2', 'Edit video'), vElement('p', 'Review the wording before posting. Leave a line empty to hide it.'));
  const look = vSelect(Object.entries(options.looks).map(([key, value]) => [key, value.label]), video.look);
  const lookLabel = vElement('label', 'Look'); lookLabel.append(look); editor.append(lookLabel);
  const fields = {}, slots = {};
  for (const [key, label, scene] of options.fields) {
    const row = vElement('label', `${scene}: ${label}`);
    const input = key === 'finance.period'
      ? vSelect(Object.entries(options.periods).map(([value, period]) => [value, period[0]]), video.fields[key])
      : vElement('input', '', 'text');
    if (key !== 'finance.period') { input.value = video.fields[key]; input.maxLength = 60; }
    fields[key] = input; row.append(input); editor.append(row);
  }
  editor.append(vElement('h2', 'Photos in each shot'));
  for (const [key, label] of options.slots) {
    const row = vElement('label', label);
    const select = vSelect(video.photos.map((name, index) => [name, `${index + 1}. ${(video.photo_views[name] || 'Photo').replaceAll('_', ' ')}`]), video.slots[key]);
    const img = vElement('img', '', 'video-shot'); img.alt = label; img.src = file(select.value);
    select.addEventListener('change', () => { img.src = file(select.value); });
    slots[key] = select; row.append(img, select); editor.append(row);
  }
  editor.append(vButton('Re-make video', async () => {
    await api('POST', `${base}/remake`, {fields: Object.fromEntries(Object.entries(fields).map(([k, el]) => [k, el.value])),
      slots: Object.fromEntries(Object.entries(slots).map(([k, el]) => [k, el.value])), look: look.value});
    videoRoute();
  })); root.append(editor);
  const ask = vElement('section', '', 'card');
  ask.append(vElement('h2', 'Ask for a change'));
  const request = vElement('textarea', '', 'text'); request.maxLength = 300;
  request.placeholder = 'Start with the side photo and change the payment to $189';
  request.setAttribute('aria-label', 'Describe your video change');
  const preview = vElement('div');
  ask.append(request, vButton('Preview changes', async () => {
    const result = await api('POST', `${base}/suggest`, {request: request.value});
    preview.replaceChildren();
    if (result.not_possible) preview.append(vElement('p', result.not_possible));
    for (const message of result.dropped) preview.append(vElement('p', message));
    for (const change of result.changes) preview.append(vElement('p', `${change.label}: ${change.old || '(empty)'} → ${change.new || '(empty)'}`));
    if (!result.changes.length) preview.append(vElement('p', 'No changes to apply. You can edit the fields above.'));
    const decide = async decision => {
      await api('POST', `${base}/decision`, {run_id: result.run_id, decision}); videoRoute();
    };
    if (result.changes.length) preview.append(vButton('Apply and re-make', () => decide('approved')));
    preview.append(vButton('Dismiss', () => decide('rejected')));
  }), preview); root.append(ask);
  if (video.versions.length > 1) {
    const history = vElement('section', '', 'card'); history.append(vElement('h2', 'Earlier versions'));
    for (const item of [...video.versions].reverse()) {
      history.append(vButton(`Use version ${item.number}${item.number === video.current ? ' (current)' : ''}`, async () => {
        await api('POST', `${base}/version`, {number: item.number}); videoRoute();
      }));
    }
    root.append(history);
  }
  root.append(vButton(video.posted ? 'Mark not posted' : 'Mark posted', async () => {
    await api('POST', `${base}/posted`, {posted: !video.posted}); videoRoute();
  }), vButton('Delete video', async () => {
    if (!confirm('Move this video to Recently deleted?')) return;
    await api('DELETE', base); location.hash = '#/videos';
  }));
}
