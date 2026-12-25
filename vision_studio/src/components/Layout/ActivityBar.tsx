import { useEffect } from 'react';
import { useSettingsStore } from '../../stores/useSettingsStore';
import { SIDEBAR_TABS, TAB_TITLES, resolveTab, type SidebarTab } from '../../lib/navigation';
import { Files, GitBranch, MessageSquare, Search, Settings, BookOpen, Cpu, type LucideIcon } from 'lucide-react';

const TAB_ICONS: Record<SidebarTab, LucideIcon> = {
  explorer: Files,
  notebooks: BookOpen,
  models: Cpu,
  search: Search,
  git: GitBranch,
  chat: MessageSquare,
};

export default function ActivityBar() {
  const setSettingsOpen = useSettingsStore((state) => state.setSettingsModalOpen);
  const activeTab = useSettingsStore((state) => resolveTab(state.activeSidebarTab));
  const setActiveTab = useSettingsStore((state) => state.setActiveSidebarTab);
  const isSidebarVisible = useSettingsStore((state) => state.isSidebarVisible);
  const toggleSidebar = useSettingsStore((state) => state.toggleSidebar);

  const handleTabClick = (tab: SidebarTab) => {
    if (activeTab === tab && isSidebarVisible) {
      toggleSidebar();
    } else {
      setActiveTab(tab);
    }
  };

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') {
        e.preventDefault();
        toggleSidebar();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [toggleSidebar]);

  const renderTab = (tab: SidebarTab) => {
    const Icon = TAB_ICONS[tab];
    const isActive = activeTab === tab && isSidebarVisible;
    return (
      <button
        key={tab}
        className={`act-btn ${isActive ? 'active' : ''}`}
        onClick={() => handleTabClick(tab)}
        title={TAB_TITLES[tab]}
        aria-label={TAB_TITLES[tab]}
        aria-pressed={isActive}
      >
        <Icon size={22} strokeWidth={1.5} />
      </button>
    );
  };

  return (
    <div className="activitybar select-none">
      {SIDEBAR_TABS.filter((tab) => tab !== 'chat').map(renderTab)}
      <div className="spacer"></div>
      {renderTab('chat')}
      <button className="act-btn" onClick={() => setSettingsOpen(true)} title="Configuración" aria-label="Configuración">
        <Settings size={22} strokeWidth={1.5} />
      </button>
    </div>
  );
}
