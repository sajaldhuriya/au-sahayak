import type {DemoPage} from '../demo';
import {WebsitePage} from '../pages/WebsitePages';
import {SiteHeader} from './website/SiteHeader';
import {OfficialLink} from './website/Links';

export function Host({page, openFees, openSupport, inert}: {page: DemoPage; openFees?: () => void; openSupport?: () => void; inert?: boolean}) {
  return <div className={openFees ? 'site has-chat-preview' : 'site'} inert={inert}>
    <a className="site-skip" href="#main-content">Skip to content</a>
    <aside className="site-demo-notice" aria-label="Prototype information">
      <strong>Team PISAVA hackathon prototype</strong>
      <span>This is not an official AU Bank website. Never enter passwords, PINs, OTPs or personal banking details.</span>
    </aside>
    <SiteHeader page={page}/>
    <main className="site-wrap" id="main-content" tabIndex={-1} data-page-key={page.key}>
      <WebsitePage page={page} openFees={openFees} openSupport={openSupport}/>
    </main>
    <footer className="site-footer">
      <div className="site-wrap">
        <strong>AU Sahayak concept preview</strong>
        {page.key === 'home' && <OfficialLink href={page.officialUrl}>Official AU Bank website</OfficialLink>}
      </div>
    </footer>
  </div>;
}
