export const $ = id => document.getElementById(id);

export const el = (tag, clsName, text) => {
  const node = document.createElement(tag);
  if (clsName) node.className = clsName;
  if (text != null) node.textContent = text;
  return node;
};

export function appendTooltipLine(parent, ...parts) {
  const line = el('div');
  line.append(...parts.filter(part => part != null && part !== false));
  parent.append(line);
  return line;
}

const HTML_ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => HTML_ESCAPES[ch]);

export function status(text, ok = false) {
  const node = $('status');
  node.textContent = text;
  node.className = 'status' + (ok ? ' ok' : '');
}

export function bindBackdropClose(dialog, onClose, guard = () => false) {
  dialog.addEventListener('click', event => {
    if (guard() || event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) onClose();
  });
}
