// WKWebView asks for pending requests. Only complete JSON data crosses the boundary.
let sequence = 0;
const pending = new Map();

export function call(action, data = {}) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    pending.set(id, { request: { id, action, data }, resolve, reject });
    window.webkit?.messageHandlers?.whiplet?.postMessage(1);
  });
}

export function connect(receive, save) {
  let lastBatch = 0;
  window.whiplet = {
    save,
    exchange({ replies, events, batch }) {
      for (const reply of replies) {
        const item = pending.get(reply.id);
        if (!item) continue;
        pending.delete(reply.id);
        if (reply.error) {
          const error = new Error(reply.error);
          error.conflict = reply.conflict;
          item.reject(error);
        } else item.resolve(reply.result);
      }
      if (batch > lastBatch) {
        lastBatch = batch;
        for (const event of events) receive(event);
      }
      return JSON.stringify(Array.from(pending.values(), (item) => item.request));
    },
  };
}
