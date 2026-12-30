// The workflow owns explicitly saved descriptions. Destinations and approvals belong to the open session.
import { app } from '../../../../scripts/app.js';
import { el } from '../common/dom.js';
import { openAgentSettings, workbenchRequest } from './agent_settings.js';
import { executionTarget } from './settings_broadcast.js';

const label = (name, input) => el('label', { className: 'field' }, [el('span', { className: 'label', textContent: name }), input]);
const option = (value, textContent, disabled = false) => el('option', { value, textContent, disabled });
const hint = (textContent) => el('div', { className: 'hint meta', textContent });
const stored = (node) => (Array.isArray(node?.properties?.arisuVoiceProfiles) ? node.properties.arisuVoiceProfiles : []);

// Keep incompatible workflow records readable. The host validates every submitted field and clip.
function supportedResult(item) {
  return (
    item?.version === 1 &&
    [item.voice_profile, item.speaking_style, item.observed_delivery].every(
      (group) => group && typeof group === 'object' && !Array.isArray(group),
    )
  );
}

export const voiceLabel = (key) => {
  if (key === 'prosody') return 'Rhythm and intonation';
  if (key === 'vocal_character') return 'Vocal character';
  return key.charAt(0).toUpperCase() + key.slice(1);
};

// Keep the field names visible so a language, a dialect and an accent cannot be mistaken for one another.
export function voiceSummary(item) {
  const groups = [
    ['Voice', item?.voice_profile],
    ['Speaking style', item?.speaking_style],
    ['Sample delivery', item?.observed_delivery],
  ];
  const lines = [];
  for (const [name, traits] of groups) {
    const parts = Object.entries(traits ?? {})
      .filter(([, value]) => typeof value === 'string' && value)
      .map(([key, value]) => `${voiceLabel(key)} (${value})`);
    if (parts.length) lines.push(`${name} · ${parts.join(', ')}`);
  }
  return lines;
}

function currentNode(run) {
  const workflow = app.extensionManager?.workflow?.activeWorkflow ?? app.rootGraph ?? app.graph;
  if (run.disposed || workflow !== run.owner || !run.node || executionTarget(run.node)?.id !== run.key)
    throw new Error('The workflow or Workbench changed. Reopen the review.');
  return run.node;
}

function writeResults(run, results) {
  const node = currentNode(run);
  const tracker = run.owner.changeTracker;
  tracker?.captureCanvasState?.();
  node.graph?.beforeChange?.();
  try {
    node.properties ??= {};
    if (results.length) node.properties.arisuVoiceProfiles = results;
    else delete node.properties.arisuVoiceProfiles;
  } finally {
    node.graph?.afterChange?.();
  }
  tracker?.captureCanvasState?.();
}

function resultList(run, sources, visible, refresh, expanded) {
  const entries = stored(run.node);
  const names = new Map(sources.map((item) => [item.id, typeof item.path === 'string' ? item.path.split(/[\\/]/).at(-1) : null]));
  const details = el('details', { className: 'saved-voices', open: expanded }, [
    el('summary', { textContent: `Saved analysis (${visible.length})` }),
    hint('Only matching recordings and selections are used. Review the text before writing. Removing a result leaves notes unchanged.'),
  ]);
  for (const item of visible) {
    const name = names.get(item?.id) ?? (typeof item?.id === 'string' ? item.id : 'Unavailable reference');
    const interval = Number.isFinite(item?.start) && Number.isFinite(item?.end) ? ` · ${item.start}–${item.end} s` : '';
    const remove = el('button', { textContent: 'Remove', ariaLabel: `Remove saved analysis for ${name}${interval}` });
    const message = el('span', { role: 'alert' });
    remove.onclick = () => {
      try {
        const records = stored(currentNode(run));
        if (records !== entries) throw new Error('Saved analysis changed. Reopen the list.');
        writeResults(
          run,
          records.filter((entry) => entry !== item),
        );
        refresh();
      } catch (failure) {
        message.textContent = failure.message;
      }
    };
    const lines = voiceSummary(item);
    const skipped = !supportedResult(item);
    if (skipped) lines.unshift('To replace this result, analyze the clip again and save the new analysis.');
    details.append(
      el('div', { className: 'field' }, [
        el('strong', { textContent: name + interval + (skipped ? ' · Skipped (unsupported format)' : '') }),
        ...(lines.length ? lines.map(hint) : [hint('No voice traits')]),
        el('div', { className: 'actions' }, [remove, message]),
      ]),
    );
  }
  return details;
}

export function audioAnalysis(state, sources) {
  const { run } = state;
  const active = new Set(sources.filter((item) => item.kind === 'audio' && !item.muted).map((item) => item.id));
  const saved = stored(run?.node).filter((item) => active.has(item?.id));
  const reusable = saved.filter(supportedResult);
  const profiles = (state.agents?.profiles ?? []).filter((row) => row.kind === 'audio');
  const selected = profiles.find((row) => row.id === run?.audioId);
  const enabled = run?.voiceProfile ?? saved.length > 0;
  const error = enabled && !saved.length && !selected?.ready ? 'Select an available audio service or use Notes only.' : '';
  const options = enabled && !error ? { mode: 'voice_profile' } : undefined;
  if (options && saved.length) options.saved = reusable;
  if (options && selected?.ready) {
    options.selection_id = selected.id;
    options.revision = selected.revision;
    if (reusable.length && run.reanalyze) options.reanalyze = true;
  }

  function controls(refresh, segmentOnly = false) {
    const available = active.size > 0;
    const visible = segmentOnly ? saved : stored(run?.node);
    if (!run || (!available && !enabled && !run.audioNodeId && !visible.length)) return [];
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
      run.reanalyze = false;
      redraw('Audio Analysis');
    };
    const inputs = [];
    if (available || enabled) inputs.push(label('Audio Analysis', mode));
    if (enabled) {
      const service = el('select', { ariaLabel: 'Audio service' }, [
        option('', reusable.length ? 'Use saved results' : saved.length ? 'Review notes only' : 'Choose a service'),
        ...profiles.map((row) => option(row.id, row.label, !row.ready)),
        option('manage', 'Audio Analysis settings…'),
      ]);
      service.value = selected?.ready ? selected.id : '';
      function choose(_kind, id, status = state.agents) {
        if (run.disposed || state.run !== run) return;
        state.agents = status;
        run.audioId = id;
        run.reanalyze = false;
        redraw('Audio service');
      }
      service.onchange = () => {
        if (service.value === 'manage') {
          service.value = selected?.ready ? selected.id : '';
          openAgentSettings('audio', document.body, choose);
        } else choose('audio', service.value);
      };
      inputs.push(label('Audio service', service));
    }
    const children = [];
    if (inputs.length) children.push(el('div', { className: 'selectors paired' }, inputs));
    if (enabled) {
      if (error) children.push(el('div', { className: 'update-required', textContent: error }));
      if (selected?.ready) children.push(hint(`${selected.model} · ${selected.destination}`));
      if (reusable.length && selected?.ready) {
        const box = el('input', { type: 'checkbox', ariaLabel: 'Reanalyze saved clips', checked: !!run.reanalyze });
        box.onchange = () => {
          run.reanalyze = box.checked;
        };
        children.push(el('label', { className: 'actions' }, [box, el('span', { textContent: 'Reanalyze saved clips this time' })]));
      }
      let guidance =
        'Name the speaker in the notes. Even for local writing, approved clips go to the audio service. You review the text separately.';
      if (!available) guidance = 'No active standalone audio for this task. Writing inputs still require approval.';
      else if (saved.length && !selected?.ready) {
        guidance = reusable.length
          ? 'Reuse matching results without upload. Other clips use notes. Choose a service to analyze again.'
          : 'Review speaker notes without uploading audio. Choose a service to analyze the clips again.';
      }
      children.push(hint(guidance));
    } else if (available) children.push(hint('Identify the speaker in the notes. Saved analysis stays separate.'));
    if (visible.length) {
      const expanded = (state.dialog ?? state.body).querySelector?.('.saved-voices')?.open ?? (enabled && saved.length > 0);
      children.push(resultList(run, sources, visible, refresh, expanded));
    }
    if (run.audioNodeId) {
      const button = el('button', { textContent: 'Clear audio cache' });
      const result = el('span', { role: 'status' });
      button.onclick = async () => {
        if (run.disposed || button.disabled) return;
        button.disabled = true;
        try {
          await workbenchRequest('/clear-audio-cache', { workflow: run.workflow, node_id: run.audioNodeId }, run.authorization);
          result.textContent = 'Cache cleared. Saved results, notes and current reviews are unchanged.';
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
  return { options, error, controls, saved };
}

/** Commit only after the host and the current editor have checked the submitted selection. */
export function saveReviewedVoice(run, item, result) {
  const node = currentNode(run);
  if (run.key !== run.audioNodeId || !run.verifyVoiceSource) throw new Error('The Workbench changed. Reopen the review.');
  run.verifyVoiceSource(node, item);
  if (!result || result.id !== item.id || !result.sample_id) throw new Error('Unable to verify the analysis. Generate again.');
  const records = stored(node);
  const matches = (entry) => entry?.id === result.id && entry.sample_id === result.sample_id;
  const index = records.findIndex(matches);
  if (JSON.stringify(records[index]) !== JSON.stringify(run.submittedVoices.find(matches)))
    throw new Error('The saved result changed during review. Generate again.');
  if (index < 0 && records.length >= 64) throw new Error('Remove an old result before saving another. This Workbench holds 64 results.');
  const updated = records.slice();
  updated[index < 0 ? records.length : index] = result;
  writeResults(run, updated);
  run.submittedVoices = [...run.submittedVoices.filter((entry) => !matches(entry)), result];
  run.refreshVoices();
}

export function checkVoiceSource(original, current) {
  if (
    !original ||
    !current ||
    current.kind !== 'audio' ||
    current.muted ||
    current.path !== original.path ||
    current.root !== original.root ||
    current.revision !== original.revision ||
    JSON.stringify(current.clip) !== JSON.stringify(original.clip)
  )
    throw new Error('The source or selection changed. Generate again.');
}
