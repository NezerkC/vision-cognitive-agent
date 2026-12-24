import { useEffect, useState, type FormEvent } from 'react';
import { formatMetric } from '../../lib/format';
import { readHardware, saveToken, type Hardware } from '../../lib/modelFinder';

export default function HardwareSidebar() {
  const [hardware, setHardware] = useState<Hardware | null>(null);
  const [hasToken, setHasToken] = useState(false);
  const [token, setToken] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    readHardware()
      .then((data) => {
        setHardware(data.hardware);
        setHasToken(data.has_token);
      })
      .catch((reason: Error) => setError(reason.message));
  }, []);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    try {
      await saveToken(token.trim());
      setHasToken(true);
      setToken('');
      setMessage('Token guardado en esta PC.');
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : 'No se pudo guardar el token.');
    }
  };

  return (
    <div className="p-4 space-y-5 text-xs text-[#cccccc]">
      <section className="space-y-2">
        <h3 className="font-semibold text-white">Tu PC</h3>
        {error && <p role="alert" className="text-[#f14c4c]">{error}</p>}
        {hardware && (
          <dl className="space-y-2">
            <Reading name="Placa de video" value={hardware.gpu_name ?? 'Sin GPU NVIDIA detectada'} />
            <Reading
              name="VRAM"
              value={formatMetric(hardware.vram_total_gb, 1, ' GB')}
              detail={hardware.vram_free_gb === null ? undefined : `${formatMetric(hardware.vram_free_gb, 1, ' GB')} libres ahora`}
            />
            <Reading
              name="RAM"
              value={formatMetric(hardware.ram_total_gb, 1, ' GB')}
              detail={`${formatMetric(hardware.ram_free_gb, 1, ' GB')} libres ahora`}
            />
            <Reading
              name="Velocidad de memoria"
              value={`GPU ${formatMetric(hardware.vram_bandwidth_gbs, 0, ' GB/s')}`}
              detail={`RAM ${formatMetric(hardware.ram_bandwidth_gbs, 0, ' GB/s')}`}
            />
          </dl>
        )}
      </section>

      <form onSubmit={save} className="space-y-2 border-t border-[#3c3c3c] pt-4">
        <label htmlFor="hf-token" className="font-semibold text-white block">Token de Hugging Face</label>
        <p className="text-[#8a8a8a] leading-relaxed">
          {hasToken ? 'Ya hay un token guardado.' : 'Es opcional. Hace falta solo para modelos que piden permiso.'}
        </p>
        <input
          id="hf-token"
          type="password"
          autoComplete="off"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          placeholder={hasToken ? 'Reemplazar token' : 'Pegá tu token'}
          className="w-full bg-[#3c3c3c] border border-transparent focus:border-[#a78bfa] rounded px-2 py-1.5 outline-none"
        />
        <button
          type="submit"
          disabled={!token.trim()}
          className="w-full bg-[#3c3c3c] enabled:hover:bg-[#4c4c4c] text-white rounded py-1.5 disabled:opacity-50"
        >
          Guardar token
        </button>
        {message && <p role="status">{message}</p>}
      </form>
    </div>
  );
}

function Reading({ name, value, detail }: { name: string; value: string; detail?: string }) {
  return (
    <div>
      <dt className="text-[11px] text-[#8a8a8a]">{name}</dt>
      <dd className="text-white">{value}</dd>
      {detail && <dd className="text-[#8a8a8a]">{detail}</dd>}
    </div>
  );
}
