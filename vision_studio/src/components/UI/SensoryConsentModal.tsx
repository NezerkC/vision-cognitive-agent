import { useEffect, useState, useCallback } from 'react';
import {
  ShieldAlert,
  ShieldCheck,
  Eye,
  Mic,
  Volume2,
  Terminal,
  Check,
  X,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';
import { useNotificationStore } from '../../stores/useNotificationStore';

export type SenseKey =
  | 'vision_parietal'
  | 'oido_parietal'
  | 'habla_parietal'
  | 'ejecutor_izquierdo';

export type ConsentStatus = 'pending' | 'accepted' | 'denied';

export interface SensoryPermissionItem {
  sentido: SenseKey;
  nombre: string;
  descripcion: string;
  riesgo: 'bajo' | 'medio' | 'alto' | string;
  estado: ConsentStatus;
  requiere_aprobacion: boolean;
  mock: boolean;
  activo_real: boolean;
}

const API_BASE = 'http://127.0.0.1:8000';
const WS_URL = 'ws://127.0.0.1:8000/ws';

const SENSE_METADATA: Record<
  SenseKey,
  { label: string; subtitle: string; riskLabel: string }
> = {
  vision_parietal: {
    label: 'Visión Parietal (Pantalla / Cámara)',
    subtitle: 'Captura periódica de pantalla y acceso a cámara web',
    riskLabel: 'Riesgo Medio',
  },
  oido_parietal: {
    label: 'Oído Parietal (Micrófono)',
    subtitle: 'Escucha activa de audio y transcripción de voz en vivo',
    riskLabel: 'Riesgo Medio',
  },
  habla_parietal: {
    label: 'Habla Parietal (Síntesis de Voz)',
    subtitle: 'Emisión de voz sintética (TTS) por altavoces del sistema',
    riskLabel: 'Riesgo Bajo',
  },
  ejecutor_izquierdo: {
    label: 'Ejecutor Izquierdo (Mouse / Teclado)',
    subtitle: 'Control autónomo de puntero, teclado y comandos locales',
    riskLabel: 'Riesgo Alto',
  },
};

const SENSE_ORDER: SenseKey[] = [
  'vision_parietal',
  'oido_parietal',
  'habla_parietal',
  'ejecutor_izquierdo',
];

export default function SensoryConsentModal() {
  const addToast = useNotificationStore((state) => state.addToast);
  const [permisos, setPermisos] = useState<Record<string, SensoryPermissionItem>>({});
  const [isOpen, setIsOpen] = useState(false);
  const [isMinimized, setIsMinimized] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState<string | null>(null);
  const [requestReason, setRequestReason] = useState<string>(
    'Se detectaron sentidos periféricos configurados para activarse en modo real. Confirma qué módulos autorizas.'
  );

  const evaluateVisibility = useCallback(
    (permMap: Record<string, SensoryPermissionItem>, forceOpen = false) => {
      const items = Object.values(permMap);
      const hasPendingOrReal = items.some(
        (item) =>
          item.estado === 'pending' && (item.activo_real || item.requiere_aprobacion)
      );
      if (forceOpen || hasPendingOrReal) {
        setIsOpen(true);
        if (forceOpen) {
          setIsMinimized(false);
        }
      }
    },
    []
  );

  const fetchPermisos = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/sentidos/permisos`);
      if (!res.ok) return;
      const data = await res.json();
      if (data && data.permisos) {
        setPermisos(data.permisos);
        evaluateVisibility(data.permisos, Boolean(data.requiere_consentimiento));
      }
    } catch {
      // Backend might still be starting up
    }
  }, [evaluateVisibility]);

  useEffect(() => {
    fetchPermisos();

    let socket: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connectWs = () => {
      socket = new WebSocket(WS_URL);

      socket.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data);
          if (message.topic === 'canal.seguridad.permiso_sentidos' && message.data) {
            const payload = message.data;
            if (payload.permisos) {
              setPermisos(payload.permisos);
            }
            if (payload.motivo) {
              setRequestReason(payload.motivo);
            }
            if (payload.action === 'solicitud_permiso') {
              setIsOpen(true);
              setIsMinimized(false);
              addToast({
                type: 'warning',
                title: 'Solicitud de Activación Sensorial',
                message:
                  payload.motivo ||
                  'Un sentido periférico solicita permiso para activarse en modo real.',
              });
            } else if (payload.permisos) {
              const stillPending = Object.values(
                payload.permisos as Record<string, SensoryPermissionItem>
              ).some((item) => item.estado === 'pending');
              if (!stillPending) {
                setIsOpen(false);
              }
            }
          }
        } catch {
          // Ignore malformed WS payloads
        }
      };

      socket.onclose = () => {
        reconnectTimer = setTimeout(connectWs, 4000);
      };
    };

    connectWs();

    return () => {
      if (socket) socket.close();
      if (reconnectTimer) clearTimeout(reconnectTimer);
    };
  }, [fetchPermisos, addToast]);

  const handleDecision = async (
    sentido: SenseKey | 'todos',
    decision: 'accept' | 'deny'
  ) => {
    setIsSubmitting(`${sentido}:${decision}`);
    try {
      const res = await fetch(`${API_BASE}/api/sentidos/permisos`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sentido, decision }),
      });
      const data = await res.json();

      if (res.ok && data.permisos) {
        setPermisos(data.permisos);

        if (sentido === 'todos') {
          if (decision === 'accept') {
            addToast({
              type: 'success',
              title: 'Sentidos Periféricos Activados',
              message: 'Todos los sentidos fueron autorizados en modo real.',
            });
          } else {
            addToast({
              type: 'warning',
              title: 'Modo Seguro Activado',
              message:
                'Todos los sentidos periféricos fueron restringidos a modo simulado (Mock).',
            });
          }
          setIsOpen(false);
        } else {
          const meta = SENSE_METADATA[sentido];
          if (decision === 'accept') {
            addToast({
              type: 'success',
              title: 'Sentido Autorizado',
              message: `${meta.label} activado en modo real.`,
            });
          } else {
            addToast({
              type: 'info',
              title: 'Sentido Denegado (Modo Seguro)',
              message: `${meta.label} permanecerá en modo simulado.`,
            });
          }

          const hasRemainingPending = Object.values(
            data.permisos as Record<string, SensoryPermissionItem>
          ).some((item) => item.estado === 'pending');
          if (!hasRemainingPending) {
            setIsOpen(false);
          }
        }
      } else {
        addToast({
          type: 'error',
          title: 'Error de Permisos',
          message: data.message || 'No se pudo actualizar el permiso del sentido.',
        });
      }
    } catch {
      addToast({
        type: 'error',
        title: 'Error de Conexión',
        message: 'No se pudo contactar con el Gateway Periférico.',
      });
    } finally {
      setIsSubmitting(null);
    }
  };

  const getSenseIcon = (sense: SenseKey) => {
    switch (sense) {
      case 'vision_parietal':
        return <Eye size={16} className="text-cyan-400 shrink-0" />;
      case 'oido_parietal':
        return <Mic size={16} className="text-purple-400 shrink-0" />;
      case 'habla_parietal':
        return <Volume2 size={16} className="text-emerald-400 shrink-0" />;
      case 'ejecutor_izquierdo':
        return <Terminal size={16} className="text-amber-400 shrink-0" />;
    }
  };

  const pendingCount = SENSE_ORDER.filter(
    (k) => permisos[k]?.estado === 'pending'
  ).length;

  if (!isOpen) {
    return null;
  }

  return (
    <div className="fixed top-12 right-6 z-50 w-full max-w-md pointer-events-auto animate-in fade-in duration-200">
      <div className="bg-[#1e1e20]/95 backdrop-blur-md border border-[#3c3c3e] rounded-2xl shadow-2xl overflow-hidden text-xs">
        {/* Header Banner */}
        <div className="bg-gradient-to-r from-[#2a2438] to-[#1e1e20] px-4 py-3 border-b border-[#3c3c3e] flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-xl bg-amber-500/15 border border-amber-500/30 flex items-center justify-center text-amber-400 shrink-0">
              {pendingCount > 0 ? <ShieldAlert size={18} /> : <ShieldCheck size={18} className="text-emerald-400" />}
            </div>
            <div>
              <h3 className="font-bold text-xs text-white flex items-center gap-2">
                Consentimiento de Sentidos Periféricos
                {pendingCount > 0 && (
                  <span className="px-1.5 py-0.5 text-[10px] rounded-full bg-amber-500/20 text-amber-300 border border-amber-500/30">
                    {pendingCount} pendiente{pendingCount > 1 ? 's' : ''}
                  </span>
                )}
              </h3>
              <p className="text-[#9a9a9a] text-[10px] leading-tight mt-0.5">
                Control de privacidad y hardware al iniciar Visión OS
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1">
            <button
              onClick={() => setIsMinimized((prev) => !prev)}
              title={isMinimized ? 'Expandir panel' : 'Minimizar panel'}
              className="p-1.5 rounded-lg text-[#9a9a9a] hover:text-white hover:bg-[#2e2e32] transition-colors cursor-pointer"
            >
              {isMinimized ? <ChevronDown size={15} /> : <ChevronUp size={15} />}
            </button>
            <button
              onClick={() => setIsOpen(false)}
              title="Cerrar aviso"
              className="p-1.5 rounded-lg text-[#9a9a9a] hover:text-white hover:bg-[#2e2e32] transition-colors cursor-pointer"
            >
              <X size={15} />
            </button>
          </div>
        </div>

        {!isMinimized && (
          <>
            {/* Context explanation */}
            <div className="px-4 pt-3 pb-2 text-[11px] text-[#cccccc] leading-relaxed">
              {requestReason}
            </div>

            {/* Sense List */}
            <div className="px-4 py-2 space-y-2 max-h-[55vh] overflow-y-auto custom-scrollbar">
              {SENSE_ORDER.map((senseKey) => {
                const item = permisos[senseKey];
                const meta = SENSE_METADATA[senseKey];
                const estado = item?.estado || 'pending';
                const isReal = item ? item.activo_real : false;

                return (
                  <div
                    key={senseKey}
                    className="p-2.5 rounded-xl bg-[#252528] border border-[#3c3c3e] flex items-center justify-between gap-3"
                  >
                    <div className="flex items-start gap-2.5 min-w-0">
                      <div className="mt-0.5">{getSenseIcon(senseKey)}</div>
                      <div className="min-w-0">
                        <div className="font-semibold text-white text-[11px] flex items-center gap-1.5 flex-wrap">
                          <span>{meta.label}</span>
                          <span
                            className={`text-[9px] px-1.5 py-0.2 rounded border ${
                              estado === 'accepted'
                                ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
                                : estado === 'denied'
                                ? 'bg-rose-500/15 text-rose-300 border-rose-500/30'
                                : isReal
                                ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                                : 'bg-gray-500/15 text-gray-300 border-gray-500/30'
                            }`}
                          >
                            {estado === 'accepted'
                              ? 'Autorizado (Real)'
                              : estado === 'denied'
                              ? 'Modo Seguro (Mock)'
                              : isReal
                              ? 'Solicita Modo Real'
                              : 'Simulado (Mock)'}
                          </span>
                        </div>
                        <p className="text-[#9a9a9a] text-[10px] leading-snug mt-0.5">
                          {meta.subtitle}
                        </p>
                      </div>
                    </div>

                    {/* Individual Accept / Deny Buttons */}
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        onClick={() => handleDecision(senseKey, 'deny')}
                        disabled={isSubmitting !== null}
                        title="Denegar (Modo Seguro / Mock)"
                        className={`px-2.5 py-1.5 rounded-lg border text-[10px] font-medium transition-all flex items-center gap-1 cursor-pointer ${
                          estado === 'denied'
                            ? 'border-rose-500/50 bg-rose-500/20 text-rose-200'
                            : 'border-[#3c3c3e] bg-[#1e1e20] hover:bg-[#2e2e32] text-[#cccccc]'
                        }`}
                      >
                        <X size={12} className="text-rose-400" />
                        Denegar
                      </button>
                      <button
                        onClick={() => handleDecision(senseKey, 'accept')}
                        disabled={isSubmitting !== null}
                        title="Aceptar (Activar Hardware Real)"
                        className={`px-2.5 py-1.5 rounded-lg text-[10px] font-semibold transition-all flex items-center gap-1 cursor-pointer ${
                          estado === 'accepted'
                            ? 'bg-emerald-600 text-white shadow-sm shadow-emerald-500/20'
                            : 'bg-gradient-to-r from-[#7c6ff0] to-[#6366f1] hover:from-[#6c5ce7] hover:to-[#4f46e5] text-white'
                        }`}
                      >
                        <Check size={12} />
                        Aceptar
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Global Footer Actions */}
            <div className="bg-[#18181a] px-4 py-3 border-t border-[#3c3c3e] flex items-center justify-between gap-2 mt-2">
              <button
                onClick={() => handleDecision('todos', 'deny')}
                disabled={isSubmitting !== null}
                className="flex-1 px-3 py-2 rounded-xl border border-[#3c3c3e] bg-[#252528] hover:bg-[#2e2e32] text-[#cccccc] font-medium transition-all flex items-center justify-center gap-1.5 cursor-pointer text-[11px]"
              >
                <X size={13} className="text-rose-400" />
                Modo Seguro (Denegar Todos)
              </button>
              <button
                onClick={() => handleDecision('todos', 'accept')}
                disabled={isSubmitting !== null}
                className="flex-1 px-3 py-2 rounded-xl bg-gradient-to-r from-[#7c6ff0] to-[#6366f1] hover:from-[#6c5ce7] hover:to-[#4f46e5] text-white font-semibold transition-all shadow-lg shadow-indigo-500/20 flex items-center justify-center gap-1.5 cursor-pointer text-[11px]"
              >
                <Check size={13} />
                Aceptar Todos
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
