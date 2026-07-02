/**
 * WebSocket client with auto-reconnect and channel subscriptions.
 *
 * Usage:
 *   const ws = createWSClient();
 *   ws.subscribe("book.BTCUSDT", (data) => { ... });
 *   ws.subscribe("trades.BTCUSDT", (data) => { ... });
 */

type Handler = (data: any) => void;

const WS_URL = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`;

class WSClient {
  private socket: WebSocket | null = null;
  private handlers = new Map<string, Set<Handler>>();
  private reconnectDelay = 1000;
  private reconnectTimer: number | null = null;
  private wantOpen = false;

  connect() {
    if (this.socket && this.socket.readyState <= 1) return;
    this.wantOpen = true;
    this.socket = new WebSocket(WS_URL);

    this.socket.onopen = () => {
      this.reconnectDelay = 1000;
      // re-subscribe to all channels
      for (const channel of this.handlers.keys()) {
        this._send({ action: "subscribe", channel });
      }
    };

    this.socket.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "hello") return;
        if (msg.type === "ack") return;
        if (msg.type === "pong") return;
        if (msg.type === "error") {
          console.warn("[ws] error:", msg.error);
          return;
        }
        if (msg.channel) {
          const set = this.handlers.get(msg.channel);
          if (set) set.forEach((h) => h(msg.data));
        }
      } catch {
        /* ignore */
      }
    };

    this.socket.onclose = () => {
      this.socket = null;
      if (this.wantOpen) this._scheduleReconnect();
    };

    this.socket.onerror = () => {
      this.socket?.close();
    };
  }

  private _scheduleReconnect() {
    if (this.reconnectTimer) return;
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      this.reconnectDelay = Math.min(this.reconnectDelay * 2, 15000);
      this.connect();
    }, this.reconnectDelay);
  }

  private _send(obj: any) {
    if (this.socket && this.socket.readyState === 1) {
      this.socket.send(JSON.stringify(obj));
    }
  }

  subscribe(channel: string, handler: Handler) {
    if (!this.handlers.has(channel)) {
      this.handlers.set(channel, new Set());
      this._send({ action: "subscribe", channel });
    }
    this.handlers.get(channel)!.add(handler);
  }

  unsubscribe(channel: string, handler?: Handler) {
    if (handler) {
      this.handlers.get(channel)?.delete(handler);
    } else {
      this.handlers.delete(channel);
    }
    this._send({ action: "unsubscribe", channel });
  }

  ping() {
    this._send({ action: "ping" });
  }

  disconnect() {
    this.wantOpen = false;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.socket?.close();
    this.socket = null;
  }
}

export const wsClient = new WSClient();

// keepalive
setInterval(() => wsClient.ping(), 25000);
