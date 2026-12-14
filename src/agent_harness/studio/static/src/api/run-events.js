// SSE only requests committed metadata. All state reconciliation is read-only.
export class RunEvents {
  constructor(id, after, refresh, status, EventSourceType = globalThis.EventSource) {
    this.closed = false; this.pending = false; this.reading = false; this.cursor = after;
    this.refresh = refresh;
    this.source = new EventSourceType(`/api/v1/runs/${encodeURIComponent(id)}/events?after=${after}`);
    this.source.addEventListener('open', () => { if (!this.closed) {status('实时连接'); this.reconcile();} });
    this.source.addEventListener('update', event => {
      if (this.closed) return;
      const sequence = Number(event.lastEventId);
      if (!Number.isSafeInteger(sequence) || sequence <= 0) {this.close(); status('事件格式错误，请重新读取'); return;}
      if (sequence <= this.cursor) return;
      this.cursor = sequence;
      // A gap also triggers a complete query; no events are used as output data.
      this.reconcile();
    });
    this.source.addEventListener('error', () => { if (!this.closed) {status('连接中断，正在重连'); this.reconcile();} });
    this.source.addEventListener('end', () => { this.close(); status('记录已提交'); this.refresh(); });
    this.source.addEventListener('stream-error', () => {this.close(); status('事件存储暂不可用，请重新读取'); this.refresh();});
  }
  async reconcile() {
    this.pending = true;
    if (this.reading) return;
    this.reading = true;
    try {
      while (!this.closed && this.pending) {this.pending = false; await this.refresh();}
    } finally {this.reading = false;}
  }
  close() {this.closed = true; this.source.close();}
}
