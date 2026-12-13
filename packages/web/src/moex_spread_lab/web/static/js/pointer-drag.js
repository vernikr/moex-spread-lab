export function bindPointerDrag(handle, { axis, start, move, finish }) {
  const coordinate = axis === 'x' ? 'clientX' : 'clientY';
  handle.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    const { pointerId } = event;
    const initial = event[coordinate];
    const context = start?.(event);
    if (context === false) return;
    event.preventDefault();
    try {
      handle.setPointerCapture(pointerId);
    } catch (_) {
      // Pointer capture can be unavailable; active-pointer filtering still protects the drag.
    }
    const onMove = next => {
      if (next.pointerId === pointerId) move(next, next[coordinate] - initial, context);
    };
    const onFinish = next => {
      if (next.pointerId !== pointerId) return;
      if (next.type === 'pointerup') onMove(next);
      handle.removeEventListener('pointermove', onMove);
      handle.removeEventListener('pointerup', onFinish);
      handle.removeEventListener('pointercancel', onFinish);
      finish?.(next, context);
      try {
        if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId);
      } catch (_) {
        // Pointer cancellation may release capture before the finish callback runs.
      }
    };
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onFinish);
    handle.addEventListener('pointercancel', onFinish);
  });
}
