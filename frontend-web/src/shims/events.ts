type Listener = (...args: unknown[]) => void;

export class EventEmitter {
  private _events: Record<string, Listener[]> = {};

  on(event: string, listener: Listener): this {
    (this._events[event] ??= []).push(listener);
    return this;
  }

  addListener(event: string, listener: Listener): this {
    return this.on(event, listener);
  }

  once(event: string, listener: Listener): this {
    const wrapped: Listener = (...args: unknown[]) => {
      this.off(event, wrapped);
      listener(...args);
    };
    return this.on(event, wrapped);
  }

  off(event: string, listener: Listener): this {
    const arr = this._events[event];
    if (arr) {
      this._events[event] = arr.filter((fn) => fn !== listener);
    }
    return this;
  }

  removeListener(event: string, listener: Listener): this {
    return this.off(event, listener);
  }

  removeAllListeners(event?: string): this {
    if (event) {
      delete this._events[event];
    } else {
      this._events = {};
    }
    return this;
  }

  emit(event: string, ...args: unknown[]): boolean {
    const arr = this._events[event];
    if (!arr || arr.length === 0) return false;
    for (const fn of [...arr]) {
      fn(...args);
    }
    return true;
  }
}

export default {
  EventEmitter,
};
