// The site assistant: a small chat panel. The conversation lives in this browser tab only
// (sessionStorage); each question sends the recent turns to /assistant/. Replies are inserted
// as text, never as HTML, and links must be site paths.
(() => {
  const root = document.querySelector('[data-assistant]');
  if (!root) return;
  const panel = root.querySelector('#assistant-panel');
  const openButton = root.querySelector('[data-assistant-open]');
  const closeButton = root.querySelector('[data-assistant-close]');
  const log = root.querySelector('[data-assistant-log]');
  const form = root.querySelector('[data-assistant-form]');
  const input = form.querySelector('textarea');
  const send = form.querySelector('button[type=submit]');
  const starters = root.querySelector('[data-assistant-starters]');
  const csrf = form.querySelector('input[name=csrfmiddlewaretoken]').value;
  const STORE = 'pocus-assistant';
  const MAX_KEPT = 20;

  let history = [];
  try { history = JSON.parse(sessionStorage.getItem(STORE) || '[]'); } catch { history = []; }
  const save = () => {
    try { sessionStorage.setItem(STORE, JSON.stringify(history.slice(-MAX_KEPT))); } catch { /* private mode */ }
  };

  const add = (role, text, links = [], kind = '') => {
    const item = document.createElement('li');
    item.className = `assistant__msg assistant__msg--${role === 'user' ? 'user' : 'bot'}${kind ? ` assistant__msg--${kind}` : ''}`;
    const para = document.createElement('p');
    para.textContent = text;
    item.append(para);
    const safe = (links || []).filter(link => typeof link.path === 'string' && link.path.startsWith('/') && !link.path.startsWith('//'));
    if (safe.length) {
      const list = document.createElement('div');
      list.className = 'assistant__links';
      for (const link of safe) {
        const a = document.createElement('a');
        a.href = link.path;
        a.textContent = link.label || link.path;
        list.append(a);
      }
      item.append(list);
    }
    log.append(item);
    log.scrollTop = log.scrollHeight;
    return item;
  };

  for (const turn of history) add(turn.role, turn.content, turn.links);
  if (history.length) starters.hidden = true;

  const setOpen = open => {
    panel.hidden = !open;
    openButton.setAttribute('aria-expanded', String(open));
    root.classList.toggle('is-open', open);
    if (open) {
      window.pocusMotion?.play(panel, [
        {opacity: 0, transform: 'translateY(12px) scale(.98)'},
        {opacity: 1, transform: 'none'},
      ], {duration: 240});
      log.scrollTop = log.scrollHeight;
      input.focus();
    } else {
      openButton.focus();
    }
  };
  openButton.addEventListener('click', () => setOpen(panel.hidden));
  closeButton.addEventListener('click', () => setOpen(false));
  root.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden) setOpen(false);
  });

  const ask = async question => {
    const text = question.trim();
    if (!text || send.disabled) return;
    starters.hidden = true;
    add('user', text);
    history.push({role: 'user', content: text});
    save();
    input.value = '';
    send.disabled = true;
    const waiting = add('assistant', 'Thinking…', [], 'waiting');
    try {
      const response = await fetch(root.dataset.endpoint, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        credentials: 'same-origin',
        body: JSON.stringify({
          messages: history.map(({role, content}) => ({role, content})),
          page: location.pathname,
        }),
      });
      const data = await response.json().catch(() => ({}));
      waiting.remove();
      if (!response.ok || data.error) {
        add('assistant', data.error || 'Something went wrong. Please try again.', [], 'error');
        history.pop();  // let them ask again without a dangling question
        save();
        return;
      }
      add('assistant', data.reply, data.links);
      history.push({role: 'assistant', content: data.reply, links: data.links});
      save();
    } catch {
      waiting.remove();
      add('assistant', 'Could not reach the assistant. Check your connection and try again.', [], 'error');
      history.pop();
      save();
    } finally {
      send.disabled = false;
      input.focus();
    }
  };

  form.addEventListener('submit', event => { event.preventDefault(); ask(input.value); });
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); ask(input.value); }
  });
  starters.addEventListener('click', event => {
    const button = event.target.closest('[data-starter]');
    if (button) ask(button.textContent);
  });
})();
