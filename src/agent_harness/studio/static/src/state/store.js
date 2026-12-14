export const clone = value => structuredClone(value);

// Separate optimistic versions and serialized writers prevent a late response
// from erasing an edit made while an earlier autosave was in flight.
export class StudioStore {
  constructor(api, notify = () => {}, delay = 650) {
    this.api = api; this.notify = notify; this.delay = delay; this.generation = 0;
    this.state = {phase: 'loading', error: null, applications: [], active: null};
    this.channels = {}; this.history = {undo: [], redo: []};
  }
  async boot() {
    this.state.phase = 'loading'; this.notify('render');
    try {
      const [capabilities, catalog, profiles, templates, applications] = await Promise.all([
        this.api.capabilities(), this.api.catalog(), this.api.profiles(), this.api.templates(), this.api.applications(),
      ]);
      Object.assign(this.state, {capabilities, catalog, profiles, templates, applications, phase: 'ready', error: null});
    } catch (error) { this.state.phase = 'error'; this.state.error = error; }
    this.notify('render');
  }
  async open(id) {
    if (this.state.active) await this.flush();
    const generation = ++this.generation;
    this.state.active = null; this.state.phase = 'loading'; this.state.error = null; this.notify('render');
    try {
      const [application, draft, layout, revisions, runs] = await Promise.all([
        this.api.application(id), this.api.draft(id), this.api.layout(id), this.api.revisions(id), this.api.runs(id),
      ]);
      if (generation !== this.generation) return;
      this.channels = {
        config: {version: draft.edit_version, seq: 0, saved: 0, error: null, pending: null, timer: null},
        layout: {version: layout.edit_version, seq: 0, saved: 0, error: null, pending: null, timer: null},
      };
      this.state.active = {application, config: draft.config, layout: layout.editor_layout, revisions, runs};
      this.history = {undo: [], redo: []}; this.state.phase = 'ready';
    } catch (error) { if (generation === this.generation) {this.state.phase = 'error'; this.state.error = error;} }
    this.notify('render');
  }
  edit(fn, kind = 'config') {
    const active = this.state.active;
    this.history.undo.push({kind, value: clone(active[kind])});
    if (this.history.undo.length > 40) this.history.undo.shift();
    this.history.redo = [];
    fn(active[kind]); this.dirty(kind);
  }
  dirty(kind) {
    const channel = this.channels[kind]; channel.seq++; channel.error = null;
    clearTimeout(channel.timer);
    channel.timer = setTimeout(() => { this.save(kind).catch(() => {}); }, this.delay);
    this.notify('save');
  }
  undo(redo = false) {
    const from = redo ? this.history.redo : this.history.undo;
    const to = redo ? this.history.undo : this.history.redo;
    const entry = from.pop(); if (!entry) return;
    to.push({kind: entry.kind, value: clone(this.state.active[entry.kind])});
    this.state.active[entry.kind] = entry.value; this.dirty(entry.kind);
  }
  async save(kind) {
    const channel = this.channels[kind]; clearTimeout(channel.timer);
    if (channel.pending) { await channel.pending; if (channel.saved !== channel.seq) return this.save(kind); return; }
    if (channel.saved === channel.seq) return;
    const active = this.state.active;
    const seq = channel.seq; const payload = clone(active[kind]);
    channel.error = null;
    channel.pending = (async () => {
      try {
        const result = kind === 'config'
          ? await this.api.saveDraft(active.application.id, payload, channel.version)
          : await this.api.saveLayout(active.application.id, payload, channel.version);
        channel.version = result.edit_version; channel.saved = seq;
        if (channel.seq === seq) active[kind] = kind === 'config' ? result.config : result.editor_layout;
      } catch (error) { channel.error = error; throw error; }
      finally { channel.pending = null; this.notify('save'); }
    })();
    this.notify('save');
    await channel.pending;
    if (channel.saved !== channel.seq) return this.save(kind);
  }
  async flush() {
    const results = await Promise.allSettled(['config', 'layout'].map(kind => this.save(kind)));
    const failure = results.find(result => result.status === 'rejected');
    if (failure) throw failure.reason;
  }
  unsaved() { return Object.values(this.channels).some(channel => channel.seq !== channel.saved); }
  async refreshLists() {
    const active = this.state.active;
    const [application, revisions, runs] = await Promise.all([
      this.api.application(active.application.id), this.api.revisions(active.application.id), this.api.runs(active.application.id),
    ]);
    if (this.state.active === active) Object.assign(active, {application, revisions, runs});
  }
}
