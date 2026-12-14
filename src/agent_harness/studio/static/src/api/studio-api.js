// All execution and persisted state belong to the same-origin Studio service.
export class APIError extends Error {
  constructor(status, payload) {
    super(payload.error.message);
    this.name = 'APIError';
    this.status = status;
    this.issue = payload.error;
    this.issues = payload.issues || [payload.error];
  }
}

export class StudioAPI {
  constructor(fetcher = globalThis.fetch.bind(globalThis)) { this.fetcher = fetcher; }
  async request(path, method = 'GET', body, headers = {}) {
    let response;
    try {
      response = await this.fetcher('/api/v1' + path, {
        method, headers: {...(body === undefined ? {} : {'Content-Type': 'application/json'}), ...headers},
        ...(body === undefined ? {} : {body: JSON.stringify(body)}),
      });
    } catch (error) {
      throw new APIError(0, {error: {code: 'network_error', message: `无法连接服务：${error.message}`, field_path: '', retryable: true}});
    }
    if (response.status === 204) return null;
    const contentType = response.headers.get('content-type');
    if (!contentType || !contentType.includes('application/json')) {
      throw new APIError(response.status, {error: {code: 'invalid_response', message: `服务返回非 JSON 响应（${response.status}）`, field_path: ''}});
    }
    const payload = await response.json();
    if (!response.ok) throw new APIError(response.status, payload);
    return payload;
  }
  capabilities() { return this.request('/capabilities'); }
  catalog() { return this.request('/tools'); }
  profiles() { return this.request('/model-profiles'); }
  templates() { return this.request('/templates'); }
  applications() { return this.request('/applications'); }
  create(application) { return this.request('/applications', 'POST', application); }
  application(id) { return this.request(`/applications/${id}`); }
  metadata(id, body) { return this.request(`/applications/${id}`, 'PATCH', body); }
  copy(id, name) { return this.request(`/applications/${id}/copy`, 'POST', {name}); }
  delete(id) { return this.request(`/applications/${id}`, 'DELETE'); }
  draft(id) { return this.request(`/applications/${id}/draft`); }
  layout(id) { return this.request(`/applications/${id}/layout`); }
  saveDraft(id, config, version) { return this.request(`/applications/${id}/draft`, 'PUT', {config, edit_version: version}); }
  saveLayout(id, layout, version) { return this.request(`/applications/${id}/layout`, 'PUT', {editor_layout: layout, edit_version: version}); }
  validate(id, mode = 'simulate') { return this.request(`/applications/${id}/validate?mode=${encodeURIComponent(mode)}`, 'POST'); }
  preflight(id, source, mode) { return this.request(`/applications/${id}/preflight`, 'POST', {source, mode}); }
  budgets() { return this.request('/budget-accounts'); }
  budgetChanges(id) { return this.request(`/budget-accounts/${id}/changes`); }
  updateBudget(id, body) { return this.request(`/budget-accounts/${id}/limit`, 'PUT', body); }
  revisions(id) { return this.request(`/applications/${id}/revisions`); }
  revision(id, revision) { return this.request(`/applications/${id}/revisions/${revision}`); }
  saveRevision(id, version, notes, mode = 'simulate') { return this.request(`/applications/${id}/revisions`, 'POST', {edit_version: version, notes, mode}); }
  selectRevision(id, revision) { return this.request(`/applications/${id}/current-revision`, 'PUT', {revision_id: revision}); }
  restore(id, revision, version) { return this.request(`/applications/${id}/draft/restore`, 'POST', {revision_id: revision, edit_version: version}); }
  runs(id) { return this.request(`/runs?application_id=${encodeURIComponent(id)}`); }
  submit(body, key) { return this.request('/runs', 'POST', body, {'Idempotency-Key': key}); }
  retry(id, key) { return this.request(`/runs/${id}/retry`, 'POST', undefined, {'Idempotency-Key': key}); }
  cancel(id) { return this.request(`/runs/${id}/cancel`, 'POST'); }
  run(id) { return this.request(`/runs/${id}`); }
  executions(id) { return this.request(`/runs/${id}/executions`); }
  attempts(id) { return this.request(`/runs/${id}/model-attempts`); }
  httpRequests(id) { return this.request(`/runs/${id}/http-requests`); }
  tools(id) { return this.request(`/runs/${id}/tool-executions`); }
  snapshot(id) { return this.request(`/runs/${id}/snapshot`); }
  candidates(id) { return this.request(`/runs/${id}/candidates`); }
  checks(id) { return this.request(`/runs/${id}/checks`); }
  reviews(id) { return this.request(`/runs/${id}/reviews`); }
  approvals(id) { return this.request(`/runs/${id}/approvals`); }
}
