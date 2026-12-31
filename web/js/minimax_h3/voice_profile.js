// The workflow stores the service ID and saved descriptions. Resolve the service from the current catalog.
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

function writeAudioProperty(run, name, value) {
  const node = currentNode(run);
  const tracker = run.owner.changeTracker;
  tracker?.captureCanvasState?.();
  node.graph?.beforeChange?.();
  try {
    node.properties ??= {};
    if (value.length) node.properties[name] = value;
    else delete node.properties[name];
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
        const remaining = records.filter((entry) => entry !== item);
        writeAudioProperty(run, 'arisuVoiceProfiles', remaining);
        if (!remaining.length) run.useSavedVoices = true;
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

function toggle(label, checked, change) {
  const input = el('input', { type: 'checkbox', ariaLabel: label, checked });
  input.onchange = () => change(input.checked);
  return el('label', { className: 'actions' }, [input, el('span', { textContent: label })]);
}

export function audioAnalysis(state, sources) {
  const { run } = state;
  const node = run?.node;
  const clips = sources.filter((item) => item.kind === 'audio' && !item.muted);
  const active = new Set(clips.map((item) => item.id));
  const entries = stored(node);
  const saved = entries.filter((item) => active.has(item?.id));
  const reusable = saved.filter(supportedResult);
  const profiles = (state.agents?.profiles ?? []).filter((row) => row.kind === 'audio');
  const serviceId = node?.properties?.arisuAudioServiceId ?? '';
  const service = profiles.find((row) => row.id === serviceId && row.ready);
  // A writing request can only carry saved text. Even a selected service belongs to the separate analysis action.
  const writing = saved.length && run?.useSavedVoices !== false ? { mode: 'voice_profile', saved: reusable } : undefined;

  function request() {
    if (!clips.length || (!service && !reusable.length)) throw new Error('Select audio and an available service or a saved analysis.');
    const options = { mode: 'voice_profile' };
    if (reusable.length) options.saved = reusable;
    if (service) {
      options.selection_id = service.id;
      options.revision = service.revision;
      if (run.reanalyze) options.reanalyze = true;
    }
    run.reanalyze = false;
    return {
      options,
      sources: clips.map(({ id, kind, root, path, clip, note }) => ({ id, kind, root, path, clip, note: note ?? '' })),
    };
  }

  function writingControls() {
    if (!saved.length) return [];
    return [
      toggle('Use saved analysis', !!writing, (checked) => {
        run.useSavedVoices = checked;
      }),
    ];
  }

  function hasControls(segmentOnly = false) {
    return !!(run && (active.size || run.hasAudioCache || (!segmentOnly && entries.length)));
  }

  function controls(refresh, analyze, { segmentOnly = false, showWriting = true } = {}) {
    if (!hasControls(segmentOnly)) return [];
    const visible = segmentOnly ? saved : entries;
    const children = [];
    if (active.size) {
      const picker = el('select', { ariaLabel: 'Audio service' }, [
        option('', reusable.length ? 'Saved results only' : 'Choose a service'),
        ...profiles.map((row) => option(row.id, row.label, !row.ready)),
        option('manage', 'Audio Analysis settings…'),
      ]);
      picker.value = service?.id ?? '';
      function choose(_kind, id, status = state.agents) {
        if (run.disposed || state.run !== run || run.node !== node) return;
        if (id !== serviceId) writeAudioProperty(run, 'arisuAudioServiceId', id);
        state.agents = status;
        run.reanalyze = false;
        refresh();
        (state.dialog ?? state.body).querySelector?.('[aria-label="Audio service"]')?.focus();
      }
      picker.onchange = () => {
        if (picker.value === 'manage') {
          picker.value = service?.id ?? '';
          openAgentSettings('audio', document.body, choose);
        } else choose('audio', picker.value);
      };
      const action = el('button', {
        textContent: !service && reusable.length ? 'Review saved analysis' : 'Analyze audio',
        disabled: !!(run.running || run.analysis?.running || (!service && !reusable.length)),
        onclick: analyze,
      });
      children.push(el('div', { className: 'audio-action' }, [label('Audio service', picker), action]));
      if (service) {
        children.push(hint(`${service.model} · ${service.destination} · You approve each upload before analysis.`));
        if (reusable.length || run.hasAudioCache) {
          children.push(
            toggle('Reanalyze saved or cached clips', !!run.reanalyze, (checked) => {
              run.reanalyze = checked;
            }),
          );
        }
      }
      if (showWriting) children.push(...writingControls());
      children.push(
        hint(
          saved.length && !reusable.length
            ? 'No compatible results. Review speaker notes before writing or analyze the clips again.'
            : 'Writing uses speaker notes and any selected saved results. It never uploads audio.',
        ),
      );
    }
    if (visible.length) {
      const expanded = (state.dialog ?? state.body).querySelector?.('.saved-voices')?.open ?? saved.length > 0;
      children.push(resultList(run, sources, visible, refresh, expanded));
    }
    if (run.hasAudioCache) {
      const button = el('button', { textContent: 'Clear audio cache' });
      const result = el('span', { role: 'status' });
      button.onclick = async () => {
        if (run.disposed || button.disabled) return;
        button.disabled = true;
        try {
          await workbenchRequest('/clear-audio-cache', { workflow: run.workflow, node_id: run.key }, run.authorization);
          run.hasAudioCache = false;
          if (run.analysis?.running) run.analysis.cacheCleared = true;
          result.textContent = 'Cache cleared. Saved results, notes and current reviews are unchanged.';
          if (!hasControls(segmentOnly)) refresh();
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
  return { writing, request, hasControls, controls, writingControls, saved };
}

/** Commit only after the host and the current editor have checked the submitted selection. */
export function saveReviewedVoice(run, item, result) {
  const node = currentNode(run);
  if (run.key !== run.audioNodeId || !run.verifyVoiceSource) throw new Error('The Workbench changed. Reopen the review.');
  run.verifyVoiceSource(node, item);
  if (!result || result.id !== item.id || !result.sample_id) throw new Error('Unable to verify the analysis. Start a new review.');
  const records = stored(node);
  const matches = (entry) => entry?.id === result.id && entry.sample_id === result.sample_id;
  const index = records.findIndex(matches);
  if (JSON.stringify(records[index]) !== JSON.stringify(run.submittedVoices.find(matches)))
    throw new Error('The saved result changed during review. Start a new review.');
  if (index < 0 && records.length >= 64) throw new Error('Remove an old result before saving another. This Workbench holds 64 results.');
  const updated = records.slice();
  updated[index < 0 ? records.length : index] = result;
  writeAudioProperty(run, 'arisuVoiceProfiles', updated);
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
    throw new Error('The source or selection changed. Start a new review.');
}
