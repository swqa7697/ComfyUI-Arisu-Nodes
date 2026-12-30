import { closeOnBackdropClick, el } from '../common/dom.js';
import { AUDIO_ICON } from '../common/resource_browser.js';
import { DIRECTOR_STYLE } from './director_style.js';

// The audio dialog uses the compact Director editor style even when only Prompt Workbench is enabled.
export function installWorkbenchStyles() {
  if (!document.getElementById('arisu-workbench-style')) {
    document.head.append(el('style', { id: 'arisu-workbench-style', textContent: DIRECTOR_STYLE }));
  }
}

// A render can follow a select change, a graph edit, or an asynchronous status update.
// Keep the active control, caret and scroll when its part of the form still exists.
export function retainFocus(root) {
  const active = document.activeElement;
  if (!active || !root.contains(active)) return () => {};
  const asset = active.closest('[data-asset]')?.dataset.asset;
  const key = (control) => control.dataset.focus ?? control.ariaLabel ?? control.textContent;
  const selector = 'button,input,textarea,select,summary';
  const matches = () =>
    Array.from(root.querySelectorAll(selector)).filter(
      (control) =>
        control.tagName === active.tagName && key(control) === key(active) && control.closest('[data-asset]')?.dataset.asset === asset,
    );
  const index = matches().indexOf(active);
  const start = active.selectionStart,
    end = active.selectionEnd;
  return () => {
    const next = matches()[index];
    next?.focus({ preventScroll: true });
    if (start != null && next?.setSelectionRange) next.setSelectionRange(start, end);
  };
}

const TITLE = 'Audio Analysis';

/** The two nodes share a dialog, but each reads its own current clips and notes on submission. */
export function audioLauncher(state, audio, { refresh, analyze, fallback }) {
  if (!audio.hasControls()) return [];
  const button = el('button', { className: 'audio-launcher', ariaLabel: TITLE, onclick: open });
  button.setAttribute('aria-haspopup', 'dialog');
  button.innerHTML = AUDIO_ICON;
  button.append(el('span', { textContent: TITLE }));
  return [button];

  function open() {
    if (state.dialog?.open) return;
    const dialog = el('dialog', { className: 'arisu-director-dialog compact audio-analysis', ariaLabel: TITLE });
    const close = el('button', {
      className: 'dialog-close',
      textContent: '×',
      title: 'Close',
      ariaLabel: 'Close',
      onclick: () => dialog.close(),
    });
    const body = el('div', { className: 'dialog-body stack' });
    dialog.append(
      el('header', { className: 'dialog-head bar' }, [el('div', { className: 'dialog-title' }, [el('h2', { textContent: TITLE })]), close]),
      body,
    );
    closeOnBackdropClick(dialog);
    dialog.addEventListener('keydown', (event) => event.stopPropagation());
    function start() {
      dialog.close();
      return analyze();
    }
    function focusFirst() {
      (body.querySelector?.('select,summary,button:enabled') ?? close).focus({ preventScroll: true });
    }
    state.dialog = dialog;
    state.refreshEditor = ({ audio }) => {
      const controls = audio.controls(refresh, start, { showWriting: false });
      if (!controls.length) return dialog.close();
      const restore = retainFocus(dialog);
      const top = body.scrollTop;
      body.replaceChildren(...controls);
      body.scrollTop = top;
      restore();
      // Removing the focused result can also remove its button.
      if (dialog.open && document.activeElement === document.body) focusFirst();
    };
    dialog.onclose = () => {
      dialog.remove();
      if (state.dialog !== dialog) return;
      state.dialog = null;
      state.refreshEditor = null;
      const opener = state.body.querySelector?.('.audio-launcher') ?? state.body.querySelector?.(fallback);
      opener?.focus({ preventScroll: true });
    };
    state.refreshEditor({ audio });
    document.body.append(dialog);
    dialog.showModal();
    focusFirst();
  }
}
