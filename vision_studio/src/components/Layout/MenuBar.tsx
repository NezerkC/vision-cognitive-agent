import { useState, useRef, useEffect } from 'react';
import { useSettingsStore } from '../../stores/useSettingsStore';
import { editHistory, saveActiveFile } from '../../lib/editorActions';

type MenuItem =
  | { divider: true }
  | { label: string; action: () => void; shortcut?: string; divider?: false };

type Menu = {
  label: string;
  items: MenuItem[];
};

export default function MenuBar() {
  const [activeMenu, setActiveMenu] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const setSettingsOpen = useSettingsStore((state) => state.setSettingsModalOpen);
  const toggleSidebar = useSettingsStore((state) => state.toggleSidebar);
  const setTerminalOpen = useSettingsStore((state) => state.setTerminalOpen);
  const setActiveSidebarTab = useSettingsStore((state) => state.setActiveSidebarTab);

  // Every item here does something, and only shortcuts that exist are listed.
  const menus: Menu[] = [
    {
      label: 'Archivo',
      items: [
        { label: 'Abrir carpeta...', action: () => setActiveSidebarTab('explorer') },
        { label: 'Guardar', shortcut: 'Ctrl+S', action: () => void saveActiveFile() },
        { divider: true },
        { label: 'Configuración', action: () => setSettingsOpen(true) }
      ]
    },
    {
      label: 'Editar',
      items: [
        { label: 'Deshacer', shortcut: 'Ctrl+Z', action: () => editHistory('undo') },
        { label: 'Rehacer', shortcut: 'Ctrl+Y', action: () => editHistory('redo') }
      ]
    },
    {
      label: 'Ver',
      items: [
        { label: 'Alternar barra lateral', shortcut: 'Ctrl+B', action: () => toggleSidebar() },
        { label: 'Alternar terminal', action: () => setTerminalOpen(!useSettingsStore.getState().isTerminalOpen) }
      ]
    },
    {
      label: 'Terminal',
      items: [{ label: 'Mostrar terminal', action: () => setTerminalOpen(true) }]
    }
  ];

  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setActiveMenu(null);
      }
    }
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  return (
    <div className="menubar relative select-none" ref={menuRef}>
      {menus.map((menu) => (
        <div key={menu.label} className="relative inline-block">
          <span 
            className={`px-2 py-1 cursor-default hover:bg-[#3c3c3c] rounded ${activeMenu === menu.label ? 'bg-[#3c3c3c]' : ''}`}
            onClick={() => setActiveMenu(activeMenu === menu.label ? null : menu.label)}
          >
            {menu.label}
          </span>
          
          {activeMenu === menu.label && (
            <div className="absolute top-full left-0 mt-1 w-64 bg-[#252526] border border-[#3c3c3c] shadow-lg rounded-md py-1 z-50 flex flex-col text-[13px]">
              {menu.items.map((item, idx) => (
                item.divider ? (
                  <div key={idx} className="h-px bg-[#3c3c3c] my-1 mx-2" />
                ) : (
                  <div 
                    key={idx} 
                    className="flex justify-between items-center px-6 py-1.5 hover:bg-[#04395e] cursor-pointer text-[#cccccc] hover:text-white"
                    onClick={() => {
                      item.action();
                      setActiveMenu(null);
                    }}
                  >
                    <span>{item.label}</span>
                    {item.shortcut && <span className="text-[#8a8a8a] text-xs">{item.shortcut}</span>}
                  </div>
                )
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
