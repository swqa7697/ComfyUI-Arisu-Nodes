// Analysis belongs to this open workflow and execution instance, independently of both writing roles.
import { app } from '../../../../scripts/app.js';
import { el } from '../common/dom.js';
import { openAgentSettings, workbenchRequest } from './agent_settings.js';
import { executionTarget } from './settings_broadcast.js';

const label = (name, input) => el('label', { className: 'field' }, [el('span', { className: 'label', textContent: name }), input]);
const option = (value, textContent, disabled = false) => el('option', { value, textContent, disabled });
const hint = (textContent) => el('div', { className: 'hint meta', textContent });

export function audioAnalysis(state) {
  const { run } = state;
  const profiles = (state.agents?.profiles ?? []).filter((row) => row.kind === 'audio');
  const selected = profiles.find((row) => row.id === run?.audioId);
  const enabled = run?.voiceProfile === true;
  const error = enabled && !selected?.ready ? 'Select an available audio service or use Notes only.' : '';
  const options =
    enabled && selected?.ready ? { mode: 'voice_profile', selection_id: selected.id, revision: selected.revision } : undefined;

  function controls(available, refresh) {
    if (!run || (!available && !enabled && !run.audioNodeId)) return [];
    function redraw(name) {
      if (run.disposed || state.run !== run) return;
      refresh();
      (state.dialog ?? state.body).querySelector?.(`[aria-label="${name}"]`)?.focus();
    }
    const mode = el('select', { ariaLabel: 'Audio Analysis' }, [
      option('notes', 'Notes only'),
      option('voice_profile', 'Voice profile', !available),
    ]);
    mode.value = enabled ? 'voice_profile' : 'notes';
    mode.onchange = () => {
      run.voiceProfile = mode.value === 'voice_profile';
      redraw('Audio Analysis');
    };
    const inputs = [];
    if (available || enabled) inputs.push(label('Audio Analysis', mode));
    if (enabled) {
      const service = el('select', { ariaLabel: 'Audio service' }, [
        option('', 'Choose a service'),
        ...profiles.map((row) => option(row.id, row.label, !row.ready)),
        option('manage', 'Audio Analysis settings…'),
      ]);
      service.value = selected?.id ?? '';
      function choose(_kind, id, status = state.agents) {
        if (run.disposed || state.run !== run) return;
        state.agents = status;
        run.audioId = id;
        redraw('Audio service');
      }
      service.onchange = () => {
        if (service.value === 'manage') {
          service.value = selected?.id ?? '';
          openAgentSettings('audio', document.body, choose);
        } else choose('audio', service.value);
      };
      inputs.push(label('Audio service', service));
    }
    const children = [];
    if (inputs.length) children.push(el('div', { className: 'selectors paired' }, inputs));
    if (enabled) {
      if (error) children.push(el('div', { className: 'update-required', textContent: error }));
      if (selected) children.push(hint(`${selected.model} · ${selected.destination}`));
      children.push(
        hint(
          available
            ? 'Name the speaker in the notes. Even for local writing, approved clips go to the audio service. You review the text separately.'
            : 'No active standalone audio for this task. Writing inputs still require approval.',
        ),
      );
    } else if (available)
      children.push(hint('Identify the speaker in the notes. Check saved descriptions after changing a source or clip.'));
    if (run.audioNodeId) {
      const button = el('button', { textContent: 'Clear audio cache' });
      const result = el('span', { role: 'status' });
      button.onclick = async () => {
        if (run.disposed || button.disabled) return;
        button.disabled = true;
        try {
          await workbenchRequest('/clear-audio-cache', { workflow: run.workflow, node_id: run.audioNodeId }, run.authorization);
          result.textContent = 'Cache cleared. Current reviews and saved notes are unchanged.';
        } catch (failure) {
          result.textContent = failure.message;
        } finally {
          button.disabled = false;
        }
      };
      children.push(el('div', { className: 'actions' }, [button, result]));
    }
    return [el('div', { className: 'field voice-settings' }, children)];
  }
  return { options, error, controls };
}

/** Commit once, after the host has rechecked the submitted file revision. */
export function saveVoiceNote(run, item, value) {
  const node = run.node;
  const workflow = app.extensionManager?.workflow?.activeWorkflow ?? app.rootGraph ?? app.graph;
  if (workflow !== run.owner || !node || executionTarget(node)?.id !== run.audioNodeId || !run.setVoiceNote)
    throw new Error('The workflow or Workbench changed. Copy the text instead.');
  const tracker = workflow.changeTracker;
  tracker?.captureCanvasState?.();
  run.setVoiceNote(node, item, value);
  tracker?.captureCanvasState?.();
}

export function checkVoiceSource(original, current, note, expected) {
  if (
    !original ||
    !current ||
    current.kind !== 'audio' ||
    current.muted ||
    note !== expected ||
    current.path !== original.path ||
    current.root !== original.root ||
    current.revision !== original.revision ||
    JSON.stringify(current.clip) !== JSON.stringify(original.clip)
  )
    throw new Error('The source, selection or original note changed. Copy the text instead.');
}
