import { beforeEach, describe, expect, it } from 'vitest';
import { useWebSocketTelemetry } from './useWebSocketTelemetry';

const node = { text: 'recuerdo', x: 0, y: 1, z: 2, w: 80 };
const store = () => useWebSocketTelemetry.getState();

describe('useWebSocketTelemetry', () => {
  beforeEach(() => useWebSocketTelemetry.setState(useWebSocketTelemetry.getInitialState(), true));

  it('starts without readings', () => {
    expect(store()).toMatchObject({ gpuName: null, telemetry: {}, emotion: null, memoryNodes: [], isConnected: false });
  });

  it('shows no memories once the gateway reports an empty store', () => {
    store().setTelemetryData({ memory_nodes: [node] });
    store().setTelemetryData({ memory_nodes: [] });

    expect(store().memoryNodes).toEqual([]);
  });

  it('drops a state the gateway can no longer read', () => {
    store().setTelemetryData({ emotion: { estado: 'calm', intensidad: 0.2 } });
    store().setTelemetryData({ emotion: null });

    expect(store().emotion).toBeNull();
  });

  it('clears the readings when the connection is lost', () => {
    store().setIsConnected(true);
    store().setTelemetryData({
      gpu_name: 'RTX',
      telemetry: { vramPercent: 40 },
      emotion: { estado: 'calm', intensidad: 0.2 },
      memory_nodes: [node],
    });
    store().setIsConnected(false);

    expect(store()).toMatchObject({ gpuName: null, telemetry: {}, emotion: null, memoryNodes: [], isConnected: false });
  });
});
