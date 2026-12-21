// Minimal RCAI log shipper for Node.js (no dependencies, Node 18+ for global fetch).
//
//   const { RCAILogger } = require("./rcai-logger");
//   const log = new RCAILogger({ baseUrl: "http://rcai:8000", token: process.env.RCAI_INGEST_TOKEN, service: "web" });
//   log.error("payment failed", { trace_id: req.headers["traceparent"], err });
//
// Batches records and POSTs them to /api/v1/ingest/logs. Never throws into the app; failed batches are counted.
class RCAILogger {
  constructor({ baseUrl, token, service, version, batchSize = 100, flushMs = 2000 }) {
    this.url = baseUrl.replace(/\/$/, "") + "/api/v1/ingest/logs";
    Object.assign(this, { token, service, version, batchSize, dropped: 0, buf: [] });
    this.timer = setInterval(() => this.flush(), flushMs);
    if (this.timer.unref) this.timer.unref();
  }

  log(level, message, extra = {}) {
    const { err, ...rest } = extra;
    const rec = { timestamp: Date.now() / 1000, level, service: this.service, message: String(message), ...rest };
    if (this.version) rec.version = this.version;
    if (err) { rec.exception = `${err.name}: ${err.message}`; rec.stack_trace = err.stack; }
    this.buf.push(rec);
    if (this.buf.length >= this.batchSize) this.flush();
  }

  info(m, e) { this.log("INFO", m, e); }
  warn(m, e) { this.log("WARN", m, e); }
  error(m, e) { this.log("ERROR", m, e); }

  async flush() {
    if (!this.buf.length) return;
    const batch = this.buf.splice(0, this.buf.length);
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const r = await fetch(this.url, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-RCAI-Ingest-Token": this.token },
          body: JSON.stringify({ logs: batch }),
        });
        if (r.ok) return;
        if (r.status < 500 && r.status !== 429) break; // client error: retrying will not help
      } catch (_) { /* network error: retry */ }
      await new Promise((res) => setTimeout(res, 500 * 2 ** attempt));
    }
    this.dropped += batch.length;
  }

  async close() { clearInterval(this.timer); await this.flush(); }
}

module.exports = { RCAILogger };
