/** Sections that do real work. Add one here only when its view is connected to something. */
export const SIDEBAR_TABS = ['explorer', 'notebooks', 'models', 'search', 'git', 'chat'] as const;

export type SidebarTab = (typeof SIDEBAR_TABS)[number];

export const TAB_TITLES: Record<SidebarTab, string> = {
  explorer: 'Explorador',
  notebooks: 'Cuadernos',
  models: 'Modelos',
  search: 'Buscar',
  git: 'Control de versiones',
  chat: 'Chat',
};

/** The stored tab, or the explorer when an older build stored a section that no longer exists. */
export function resolveTab(stored: string): SidebarTab {
  return SIDEBAR_TABS.find((tab) => tab === stored) ?? 'explorer';
}
