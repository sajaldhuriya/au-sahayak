import {useState} from 'react';
import {loadPage} from '../demo';
import type {DemoPage} from '../demo';
import {bankLinks, Icon, OfficialLink, RelatedPages} from '../components/website/Links';

const localDate = new Intl.DateTimeFormat('en-IN', {dateStyle: 'medium', timeZone: 'Asia/Kolkata'});

const quickLinks = [
  {title: 'Savings accounts', detail: 'Compare account types.', icon: 'BankPlum', href: '/savings'},
  {title: 'Credit cards', detail: 'Explore AU cards.', icon: 'CardPlum', href: bankLinks.creditCards},
  {title: 'Fixed deposits', detail: 'Explore deposit options.', icon: 'CashPlum', href: bankLinks.fixedDeposits},
  {title: 'Customer support', detail: 'Find service channels.', icon: 'HelpPlum', href: '/support'},
];

function SavingsHome({page}: {page: DemoPage}) {
  return <>
    <section className="site-home-hero" aria-labelledby="home-heading">
      <div className="site-home-copy">
        <p className="site-hero-category">Personal banking <span> / &nbsp; Savings</span></p>
        <h1 id="home-heading">Savings for<br/>what’s next.</h1>
        <p className="site-hero-summary">{page.summary}</p>
        <p className="site-hero-summary mobile-summary">Explore accounts and check how to get started.</p>
        <div className="site-actions">
          <a className="site-button site-button-orange" href="/savings">Explore savings</a>
          <a className="site-button secondary-site hero-fees-link" href="/fees">View charges</a>
        </div>
      </div>
      <div className="site-hero-image"><img src="/assets/Hero.png" alt="" fetchPriority="high"/></div>
    </section>
    <section className="site-quick-links" aria-labelledby="quick-links-heading">
      <h2 id="quick-links-heading">Quick links</h2>
      <div className="site-quick-grid">
        {quickLinks.map(link => <a className="site-quick-card" key={link.title} href={link.href}>
          <Icon name={link.icon}/><h3>{link.title}</h3><p>{link.detail}</p>
        </a>)}
      </div>
    </section>
  </>;
}

function ProductDetails({page, openFees}: {page: DemoPage; openFees?: () => void}) {
  const {source} = page;
  return <div className="site-details site-product-details">
    <section className="site-facts" aria-labelledby="facts-heading">
      <h2 id="facts-heading">Account details</h2>
      <dl>{page.facts.map(fact => <div key={fact.title}><dt>{fact.title}</dt><dd>{fact.text}</dd></div>)}</dl>
    </section>
    <section className="site-fee-panel" aria-labelledby="balance-fee">
      <h2 id="balance-fee">Monthly balance fees</h2>
      {source ? <>
        <p>{source.text}</p>
        <div className="site-fee-dates">
          <p>Schedule effective <time dateTime={source.effectiveFrom}>{localDate.format(new Date(source.effectiveFrom))}</time></p>
          <p>Source checked <time dateTime={source.verifiedAt.slice(0, 10)}>{localDate.format(new Date(source.verifiedAt))}</time></p>
        </div>
        <OfficialLink href={source.sourceUrl}>Read the official fee table (PDF)</OfficialLink>
      </> : <p>We couldn’t confirm this fee from the available official source.</p>}
      <OfficialLink href={page.feesUrl}>View AU’s full schedule of charges</OfficialLink>
      {openFees && <button className="site-button" onClick={openFees}>Ask about charges</button>}
    </section>
  </div>;
}

function FeesGuide({facts}: {facts: DemoPage['facts']}) {
  const [variant, setVariant] = useState('/digital-savings');
  const product = loadPage(variant);
  return <section className="site-section" aria-labelledby="fees-guide">
    <h2 id="fees-guide">How to find your fee</h2>
    <ol className="site-fee-steps">
      {facts.map(fact => <li key={fact.title}><h3>{fact.title}</h3><p>{fact.text}</p></li>)}
    </ol>
    <div className="site-fee-panel fee-variant">
      <label htmlFor="fee-variant">Savings account variant</label>
      <select id="fee-variant" value={variant} onChange={event => setVariant(event.target.value)}>
        <option value="/digital-savings">AU Digital Savings Account</option>
        <option value="/value-savings">AU Value Savings Account</option>
      </select>
      {product?.source && <>
        <p>{product.source.text}</p>
        <OfficialLink href={product.source.sourceUrl}>View official PDF fee table</OfficialLink>
      </>}
    </div>
  </section>;
}

function SupportOptions({page}: {page: DemoPage}) {
  return <section className="site-section" aria-labelledby="support-options">
    <h2 id="support-options">Support options</h2>
    <div className="site-support-grid">
      {page.facts.map(fact => <article key={fact.title}>
        <h3>{fact.title}</h3>
        <p>{fact.text}</p>
        <OfficialLink href={fact.link?.url ?? page.officialUrl}>{fact.link?.label ?? 'View AU’s contact options'}</OfficialLink>
      </article>)}
    </div>
  </section>;
}

const pageActions: Record<string, string> = {
  savings: 'View all savings accounts on AU',
  fees: 'Open official AU schedule',
  support: 'Open official AU support',
};

const relatedHeadings: Record<string, string> = {
  savings: 'Compare the two accounts',
  fees: 'Savings accounts in this demo',
};

export function WebsitePage({page, openFees, openSupport}: {page: DemoPage; openFees?: () => void; openSupport?: () => void}) {
  if (page.key === 'home') return <SavingsHome page={page}/>;
  const hasProduct = !!page.product;

  return <>
    <section className="site-page-intro">
      <a className="site-back" href={hasProduct ? '/savings' : '/'}><Icon name="BackPlum"/>
        {hasProduct ? 'Savings accounts' : 'Home'}
      </a>
      <h1>{page.title}</h1>
      <p>{page.summary}</p>
      <div className="site-actions">
        <OfficialLink href={page.officialUrl}>{pageActions[page.key] ?? 'View account on AU Bank'}</OfficialLink>
        {openFees && (page.key === 'savings' || page.key === 'fees') &&
          <button className="site-button secondary-site" onClick={openFees}>Ask about charges</button>}
        {openSupport && page.key === 'support' &&
          <button className="site-button secondary-site" onClick={openSupport}>Ask AU Sahayak</button>}
      </div>
    </section>
    {hasProduct && <ProductDetails page={page} openFees={openFees}/>}
    {page.key === 'fees' && <FeesGuide facts={page.facts}/>}
    {page.key === 'support' && <SupportOptions page={page}/>}
    <RelatedPages heading={relatedHeadings[page.key] ?? 'Explore more'} cards={page.related}/>
  </>;
}
