import { EVENTS, emit } from './events.js';

async function readJson(response) {
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 409 && data.error === 'dataset_epoch mismatch') {
      emit(EVENTS.STALE_EPOCH);
      throw Error('Данные обновились. Обновляем каталог…');
    }
    throw Error(data.error || `Request failed (${response.status})`);
  }
  return data;
}

export function api(path, body, signal) {
  // The signal must reach GETs too: a superseded catalog read otherwise lands after a newer one.
  const init = body ? { signal, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { signal };
  return window.fetch(path, init).then(readJson);
}

export async function apiStream(path, body, signal, onProgress) {
  const response = await window.fetch(path, {
    signal,
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Progress-Stream': '1' },
    body: JSON.stringify(body),
  });
  if (!response.ok || !(response.headers.get('Content-Type') || '').toLowerCase().includes('ndjson') || !response.body) {
    return readJson(response);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let result = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (value || done) buffer += decoder.decode(value, { stream: !done });
    const lines = (done ? buffer + '\n' : buffer).split('\n');
    buffer = lines.pop();
    for (const raw of lines) {
      const line = raw.trim();
      if (!line) continue;
      const message = JSON.parse(line);
      if (message.type === 'progress') onProgress?.(message);
      else if (message.type === 'error') throw Error(message.error || 'Request failed');
      else if (message.type === 'result') result = message.data;
    }
    if (done) break;
  }
  if (result == null) throw Error('Пустой ответ сервера');
  return result;
}
