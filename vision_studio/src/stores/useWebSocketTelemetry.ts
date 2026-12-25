import { create } from 'zustand';

export interface MemoryNode4D {
  text: string;
  x: number;
  y: number;
  z: number;
  w: number;
}

/** Hardware readings as sent by the gateway (cognitivo/gestor_llamacpp.py). null means not available. */
export interface TelemetryData {
  cpuPercent?: number | null;
  ramUsedGb?: number | null;
  ramTotalGb?: number | null;
  ramPercent?: number | null;
  gpuName?: string | null;
  vramUsedGb?: number | null;
  vramTotalGb?: number | null;
  vramPercent?: number | null;
  gpuTemp?: number | null;
  cpuTemp?: number | null;
  disks?: { name: string; freeGb: number; totalGb: number; percent: number }[];
}

/** Affective state the backend derives from homeostasis (core/domain/homeostasis.py). */
export interface EmotionState {
  estado: string;
  intensidad: number;
}

interface TelemetryStore {
  gpuName: string | null;
  telemetry: TelemetryData;
  emotion: EmotionState | null;
  memoryNodes: MemoryNode4D[];
  isConnected: boolean;
  setTelemetryData: (data: {
    gpu_name?: string | null;
    telemetry?: TelemetryData;
    emotion?: EmotionState | null;
    memory_nodes?: MemoryNode4D[];
  }) => void;
  setIsConnected: (connected: boolean) => void;
}

// No readings until the gateway sends them: the HUD shows dashes instead of plausible-looking numbers.
export const useWebSocketTelemetry = create<TelemetryStore>((set) => ({
  gpuName: null,
  telemetry: {},
  emotion: null,
  memoryNodes: [],
  isConnected: false,

  setTelemetryData: (data) =>
    set((state) => ({
      gpuName: data.gpu_name !== undefined ? data.gpu_name : state.gpuName,
      telemetry: data.telemetry ?? state.telemetry,
      emotion: data.emotion !== undefined ? data.emotion : state.emotion,
      memoryNodes: data.memory_nodes ?? state.memoryNodes,
    })),

  // Losing the gateway clears the readings, so the last ones are not shown as current.
  setIsConnected: (connected) =>
    set(connected ? { isConnected: true } : { isConnected: false, gpuName: null, telemetry: {}, emotion: null, memoryNodes: [] }),
}));
