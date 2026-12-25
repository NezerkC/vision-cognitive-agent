import { useEffect } from 'react';
import { Activity, Gauge, MemoryStick } from 'lucide-react';
import { useWebSocketTelemetry } from '../../stores/useWebSocketTelemetry';
import { describeEvent, useActivityStore } from '../../stores/useActivityStore';
import { useEditorStore } from '../../stores/useEditorStore';
import { languageName } from '../../lib/filePresentation';
import { formatAffectiveState, formatMetric } from '../../lib/format';

export default function StatusBar() {
  const { gpuName, telemetry, emotion, isConnected, setTelemetryData, setIsConnected } = useWebSocketTelemetry();
  const cursor = useEditorStore((state) => state.cursor);
  const activeFile = useEditorStore((state) => state.files.find((file) => file.path === state.activePath));

  useEffect(() => {
    const wsUrl = 'ws://127.0.0.1:8000/ws';
    let socket: WebSocket | null = null;
    let reconnectTimeout: any = null;

    function connect() {
      socket = new WebSocket(wsUrl);

      socket.onopen = () => {
        setIsConnected(true);
      };

      socket.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data);
          if (message.topic === 'canal.telemetria.realtime' && message.data) {
            setTelemetryData(message.data);
          }
          const activity = describeEvent(message.topic);
          if (activity) useActivityStore.getState().add(activity);
        } catch (e) {
          // parse notice
        }
      };

      socket.onclose = () => {
        setIsConnected(false);
        reconnectTimeout = setTimeout(connect, 3000);
      };

      socket.onerror = () => {
        setIsConnected(false);
      };
    }

    connect();

    return () => {
      if (socket) socket.close();
      if (reconnectTimeout) clearTimeout(reconnectTimeout);
    };
  }, [setTelemetryData, setIsConnected]);

  const vramPct = formatMetric(telemetry.vramPercent, 1, '%');
  const ramPct = formatMetric(telemetry.ramPercent, 1, '%');

  return (
    <div className="statusbar text-xs px-3 py-1 bg-[#1e1e1e] text-[#a0a0a0] border-t border-[#333333] font-mono">
      <div className="side">
        <div className={isConnected ? 'text-emerald-400' : 'text-amber-400'}>
          {isConnected ? '● Backend conectado' : '○ Backend sin conexión'}
        </div>
        <div className="item"><Gauge size={12} /> {gpuName ?? 'GPU'}: <span className="text-emerald-400">{vramPct} VRAM</span></div>
        <div className="item"><MemoryStick size={12} /> RAM: <span className="text-cyan-400">{ramPct}</span></div>
      </div>
      <div className="side">
        <div className="item text-purple-400" title="Estado derivado de la carga del equipo y de los modelos">
          <Activity size={12} /> Sistema: {formatAffectiveState(emotion?.estado)}
        </div>
        {activeFile && (
          <>
            <div>Ln {cursor.line}, Col {cursor.column}</div>
            <div>{languageName(activeFile.name)}</div>
          </>
        )}
      </div>
    </div>
  );
}
