import {useRef, useState} from 'react';
import type {KeyboardEvent} from 'react';
import type {DemoPage} from '../../demo';
import {bankLinks, Icon, OfficialLink} from './Links';

const bankMenus = [
  {label: 'Deposits', links: [
    {label: 'Term deposits', href: bankLinks.termDeposits}, {label: 'Fixed deposits', href: bankLinks.fixedDeposits},
  ]},
  {label: 'Cards', links: [{label: 'Credit cards', href: bankLinks.creditCards}]},
  {label: 'Loans', links: [{label: 'Personal loans', href: bankLinks.loans}]},
  {label: 'Digital Banking', links: [{label: 'AU 0101 NetBanking', href: bankLinks.netBanking}]},
];

function closeDropdown(event: KeyboardEvent<HTMLDetailsElement>) {
  if (event.key === 'Escape' && event.currentTarget.open) {
    event.currentTarget.open = false;
    event.currentTarget.querySelector('summary')?.focus();
    event.stopPropagation();
  }
}

export function SiteHeader({page}: {page: DemoPage}) {
  const [menu, setMenu] = useState(false);
  const [query, setQuery] = useState('');
  const menuButton = useRef<HTMLButtonElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const searchResults = page.navigation.filter(item => {
    const needle = query.trim().toLowerCase();
    return `${item.navLabel} ${item.label} ${item.path}`.toLowerCase().includes(needle);
  });
  const navigationLinks = page.navigation.map(item => <a href={item.path} key={item.key}
    aria-current={item.key === page.key ? 'page' : undefined}>{item.navLabel}</a>);

  return <header className="site-header" onKeyDown={event => {
    if (event.key === 'Escape' && menu) {
      event.preventDefault();
      setMenu(false);
      menuButton.current?.focus();
    }
  }}>
    <div className="site-utility">
      <div className="site-wrap site-utility-inner">
        <div className="site-segments">
          <a href="/">Personal</a>
          <a href={bankLinks.business}>Business</a>
          <a href={bankLinks.nri}>NRI</a>
          <a href={bankLinks.premium}>Premium</a>
        </div>
        <div className="site-utility-links">
          <a href={bankLinks.branches}>Locate us</a>
          <a href="/support">Customer support</a>
        </div>
      </div>
    </div>
    <div className="site-wrap site-header-inner">
      <a className="site-brand" href="/" aria-label="AU Sahayak prototype home">
        AU Sahayak <span className="site-brand-mark">Demo</span>
      </a>
      <button ref={menuButton} type="button" className="site-menu" aria-label="Toggle site navigation"
        aria-expanded={menu} aria-controls="site-nav" onClick={() => setMenu(!menu)}>
        <Icon name="MenuPlum"/>
      </button>
      <nav className={menu ? 'site-nav is-open' : 'site-nav'} id="site-nav" aria-label="Site navigation">
        <div className="site-mobile-links">{navigationLinks}<OfficialLink href="https://www.au.bank.in/">Official AU Bank site</OfficialLink></div>
        <details className="site-dropdown" name="site-header-popover" onKeyDown={closeDropdown}>
          <summary className="site-nav-trigger">Accounts <Icon name="DownSlate"/></summary>
          <div className="site-dropdown-panel">{navigationLinks}</div>
        </details>
        {bankMenus.map(group => <details className="site-dropdown" name="site-header-popover"
          key={group.label} onKeyDown={closeDropdown}>
          <summary className="site-nav-trigger">{group.label} <Icon name="DownSlate"/></summary>
          <div className="site-dropdown-panel">
            {group.links.map(link => <a key={link.href} href={link.href}>{link.label}</a>)}
          </div>
        </details>)}
      </nav>
      <div className="site-header-actions">
        <details className="site-dropdown site-search" name="site-header-popover" onKeyDown={closeDropdown}
          onToggle={event => { if (event.currentTarget.open) searchInput.current?.focus(); }}>
          <summary aria-label="Search demo pages"><Icon name="SearchDeep"/></summary>
          <div className="site-dropdown-panel">
            <input ref={searchInput} type="search" aria-label="Search demo pages" placeholder="Search demo pages"
              value={query} onChange={event => setQuery(event.target.value)}/>
            {searchResults.map(item => <a key={item.key} href={item.path}>{item.navLabel}</a>)}
            {!searchResults.length && <p role="status">No demo pages match.</p>}
          </div>
        </details>
        <OfficialLink href="https://www.au.bank.in/">Official AU Bank site</OfficialLink>
      </div>
    </div>
  </header>;
}
