import content from './data/public-pages.json';

export type PageCard = {
  key: string;
  path: string;
  label: string;
  navLabel: string;
  summary: string;
  highlights?: string[];
};
export type DemoPage = PageCard & {
  title: string;
  officialUrl: string;
  supportUrl: string;
  feesUrl: string;
  product: string | null;
  category: string | null;
  suggestions: {label: string; question: string; icon: string}[];
  facts: {title: string; text: string; link?: {label: string; url: string}}[];
  navigation: PageCard[];
  related: PageCard[];
  source: {text: string; sourceUrl: string; verifiedAt: string; effectiveFrom: string} | null;
};

type PageEntry = Omit<PageCard, 'key'> & Pick<DemoPage, 'title' | 'officialUrl'> & {
  product?: string;
  facts?: DemoPage['facts'];
  related: string[];
};
type FeeEntry = NonNullable<DemoPage['source']>;
const pages: Record<string, PageEntry> = content.pages;
const fees: Partial<Record<string, FeeEntry>> = content.fees;
const documents = {label: 'Opening documents', question: 'What documents are required to open this savings account?', icon: 'DocPlum'};
const compare = {label: 'Compare accounts', question: 'How do AU Digital and AU Value Savings Accounts differ?', icon: 'ComparePlum'};
const charges = {label: 'Fees and charges', question: 'What charges apply to this savings account?', icon: 'CashPlum'};
const help = {label: 'Troubleshoot an issue', question: 'The AU 0101 app is not working. Can you help me troubleshoot?', icon: 'HelpPlum'};
const suggestions: Record<string, DemoPage['suggestions']> = {
  home: [documents, compare, charges, help],
  savings: [compare, documents, charges, help],
  'digital-savings': [documents, {label: 'Video KYC', question: 'How does Video KYC work for AU Digital Savings?', icon: 'DiagPlum'}, charges, help],
  'value-savings': [documents, {label: 'Account eligibility', question: 'Who is eligible for the AU Value Savings Account?', icon: 'BankPlum'}, charges, compare],
  fees: [charges, {label: 'Find the fee schedule', question: 'Where can I find the AU savings account schedule of charges?', icon: 'DocPlum'}, compare, help],
  support: [help, {label: 'Support options', question: 'What customer support options are available?', icon: 'DiagPlum'}, {label: 'Digital banking help', question: 'Where can I find help with AU 0101?', icon: 'BookPlum'}, charges],
};

function pageCard(key: string): PageCard {
  const {path, label, navLabel, summary, highlights} = pages[key];
  return {key, path, label, navLabel, summary, highlights};
}

export function loadPage(path: string): DemoPage | undefined {
  const key = Object.keys(pages).find(key => pages[key].path === path);
  if (!key) return;
  const page = pages[key];
  return {
    ...pageCard(key), title: page.title, officialUrl: page.officialUrl,
    supportUrl: pages.support.officialUrl, feesUrl: pages.fees.officialUrl,
    product: page.product ?? null, facts: page.facts ?? [],
    category: key === 'support' ? 'support' : key === 'home' ? null : 'personal-banking',
    suggestions: suggestions[key],
    navigation: Object.keys(pages).map(pageCard),
    related: page.related.map(pageCard),
    source: page.product ? fees[page.product] ?? null : null,
  };
}

