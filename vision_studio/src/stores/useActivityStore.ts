import { create } from 'zustand';

const MAX_ENTRIES = 30;

interface ActivityState {
  entries: { id: number; text: string }[];
  /** True while a model is answering in the chat. */
  isThinking: boolean;
  add: (text: string) => void;
  setThinking: (isThinking: boolean) => void;
}

let nextId = 0;

/** What the agent and the backend actually did, newest last. */
export const useActivityStore = create<ActivityState>()((set) => ({
  entries: [],
  isThinking: false,
  add: (text) => set((state) => ({ entries: [...state.entries, { id: nextId++, text }].slice(-MAX_ENTRIES) })),
  setThinking: (isThinking) => set({ isThinking }),
}));

const TOPIC_TEXT: Record<string, string> = {
  'canal.cognitivo.peticion': 'Petición enviada al router de modelos',
  'canal.cognitivo.respuesta': 'Respuesta del router de modelos',
  'canal.ejecucion.accion': 'Acción a la espera de aprobación',
  'canal.ejecucion.resultado': 'Resultado de una acción',
  'canal.sensorial.archivo_recibido': 'Archivo recibido',
  'canal.imaginacion.respuesta': 'Imagen generada',
};

/** The line for an event relayed by the gateway, or null when it is not agent activity. */
export const describeEvent = (topic: string): string | null => TOPIC_TEXT[topic] ?? null;
