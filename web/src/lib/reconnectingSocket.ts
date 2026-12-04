type ConnectionState = 'connecting' | 'connected' | 'reconnecting';

export function connectWithRetry(
  url: string,
  onState: (state: ConnectionState) => void,
  onMessage: (event: MessageEvent<string>) => void,
): () => void {
  let disposed = false;
  let socket: WebSocket | undefined;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let deadline: ReturnType<typeof setTimeout> | undefined;
  let delay = 1000;

  const scheduleRetry = () => {
    onState('reconnecting');
    retry = setTimeout(connect, delay);
    delay = Math.min(delay * 2, 15_000);
  };

  function connect() {
    if (disposed) return;
    let current: WebSocket;
    try {
      current = new WebSocket(url);
    } catch {
      scheduleRetry();
      return;
    }
    socket = current;
    deadline = setTimeout(() => {
      if (current.readyState === WebSocket.CONNECTING) current.close();
    }, 10_000);
    current.onopen = () => {
      if (disposed || socket !== current) return;
      clearTimeout(deadline);
      delay = 1000;
      onState('connected');
    };
    current.onmessage = (event: MessageEvent<string>) => {
      if (!disposed && socket === current) onMessage(event);
    };
    current.onclose = () => {
      if (disposed || socket !== current) return;
      clearTimeout(deadline);
      socket = undefined;
      scheduleRetry();
    };
  }

  onState('connecting');
  connect();
  return () => {
    disposed = true;
    clearTimeout(retry);
    clearTimeout(deadline);
    socket?.close();
  };
}
