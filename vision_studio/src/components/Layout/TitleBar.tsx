import { isTauri } from '@tauri-apps/api/core';
import { getCurrentWindow } from '@tauri-apps/api/window';
import { isDirty, useEditorStore } from '../../stores/useEditorStore';

/** The app draws its own title bar, so these are the window's only controls. */
const CONTROLS = [
  { label: 'Cerrar', className: 'tl-red', run: () => getCurrentWindow().close() },
  { label: 'Minimizar', className: 'tl-yellow', run: () => getCurrentWindow().minimize() },
  { label: 'Maximizar o restaurar', className: 'tl-green', run: () => getCurrentWindow().toggleMaximize() },
];

export default function TitleBar() {
  const handleClick = (control: (typeof CONTROLS)[number]) => {
    if (!isTauri()) return;
    const hasUnsaved = useEditorStore.getState().files.some(isDirty);
    if (control.label === 'Cerrar' && hasUnsaved && !window.confirm('Hay archivos sin guardar. ¿Cerrar de todos modos?')) return;
    void control.run();
  };

  return (
    <div className="titlebar" data-tauri-drag-region>
      <div className="traffic-lights">
        {CONTROLS.map((control) => (
          <button
            key={control.label}
            className={control.className}
            onClick={() => handleClick(control)}
            title={control.label}
            aria-label={control.label}
          />
        ))}
      </div>
      <div className="titlebar-title" data-tauri-drag-region>
        <svg width="13" height="13" viewBox="0 0 24 24" aria-hidden="true" className="pointer-events-none">
          <path fill="#a78bfa" d="M12 2l1.8 5.6L19 9.5l-5.2 1.9L12 17l-1.8-5.6L5 9.5l5.2-1.9L12 2z"/>
        </svg>
        vision-studio — cognitive-agent
      </div>
      <div className="titlebar-spacer" data-tauri-drag-region></div>
    </div>
  );
}
