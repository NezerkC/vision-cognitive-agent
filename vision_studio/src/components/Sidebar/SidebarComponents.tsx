import FileTree from './FileTree';
import ProjectManager from './ProjectManager';
import SidebarChat from './SidebarChat';
import NotebooksView from '../Notebooks/NotebooksView';
import HardwareSidebar from '../Models/HardwareSidebar';
import GitPanel from '../Git/GitPanel';
import SearchPanel from '../Search/SearchPanel';
import { useSettingsStore } from '../../stores/useSettingsStore';
import { TAB_TITLES, resolveTab } from '../../lib/navigation';
import { X } from 'lucide-react';

export default function SidebarComponents() {
  const activeTab = useSettingsStore((state) => resolveTab(state.activeSidebarTab));
  const isSidebarVisible = useSettingsStore((state) => state.isSidebarVisible);
  const setSidebarVisible = useSettingsStore((state) => state.setSidebarVisible);

  return (
    <div className={`sidebar select-none ${isSidebarVisible ? '' : 'invisible'}`}>
      <div className="sidebar-header text-[#cccccc] font-semibold tracking-wide text-xs px-3 py-2 uppercase flex items-center justify-between border-b border-[#3c3c3c]">
        <span>{TAB_TITLES[activeTab]}</span>
        <button 
          onClick={() => setSidebarVisible(false)}
          className="p-1 hover:bg-[#3c3c3c] rounded text-gray-400 hover:text-white transition-colors"
          title="Cerrar Barra Lateral (Ctrl+B)"
        >
          <X size={14} />
        </button>
      </div>
      
      <div className="sidebar-project no-scrollbar flex-1 overflow-y-auto relative flex flex-col">
        {activeTab === 'explorer' && (
          <div className="flex flex-col h-full space-y-2">
            <ProjectManager />
            <div className="border-t border-[#3c3c3c] pt-1 flex-1 overflow-y-auto">
              <FileTree />
            </div>
          </div>
        )}

        {activeTab === 'models' && <HardwareSidebar />}
        {activeTab === 'search' && <SearchPanel />}
        {activeTab === 'git' && <GitPanel />}

        {activeTab === 'notebooks' && (
          <div className="absolute inset-0 max-w-full overflow-hidden">
            <NotebooksView />
          </div>
        )}

        {/* Stays mounted: leaving the section must not drop the conversation or an answer in progress. */}
        <div className={`absolute inset-0 max-w-full overflow-hidden ${activeTab === 'chat' ? '' : 'hidden'}`}>
          <SidebarChat />
        </div>
      </div>
    </div>
  );
}
