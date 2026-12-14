import type {PageCard} from '../../demo';
import {Icon} from '../../widget/components/Icon';

export {Icon};

const au = 'https://www.au.bank.in';
export const bankLinks = {
  business: au + '/business-banking',
  nri: au + '/nri-banking',
  premium: au + '/premium-banking',
  branches: au + '/branch-locator',
  termDeposits: au + '/personal-banking/term-deposits',
  fixedDeposits: au + '/personal-banking/term-deposits/fixed-deposits/regular-fixed-deposits',
  creditCards: au + '/personal-banking/credit-cards',
  loans: au + '/apply-now/personal/loans',
  netBanking: au + '/personal-banking/digital-banking/au-0101/au-0101-netbanking',
};

export function OfficialLink({href, children}: {href: string; children: string}) {
  return <a className="site-official-link" href={href} target="_blank" rel="noopener">
    {children}<span aria-hidden="true">↗</span>
  </a>;
}

const pageIcons: Record<string, string> = {
  savings: 'BankPlum', 'digital-savings': 'CardPlum', 'value-savings': 'BankPlum',
  fees: 'CashPlum', support: 'HelpPlum',
};

export function RelatedPages({heading, cards}: {heading: string; cards: PageCard[]}) {
  return <section className="site-related" aria-labelledby="related-heading">
    <h2 id="related-heading">{heading}</h2>
    <div className="site-related-grid">
      {cards.map(card => <a className="site-card" key={card.key} href={card.path}>
        <span className="site-card-icon"><Icon name={pageIcons[card.key]}/></span>
        <h3>{card.label}<span aria-hidden="true">→</span></h3>
        <p>{card.summary}</p>
        {card.highlights && <ul className="site-highlights">
          {card.highlights.map(highlight => <li key={highlight}>{highlight}</li>)}
        </ul>}
      </a>)}
    </div>
  </section>;
}
