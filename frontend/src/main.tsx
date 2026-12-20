import {useCallback, useEffect, useState} from 'react';
import {createRoot} from 'react-dom/client';
import '@fontsource-variable/dm-sans';
import '@fontsource-variable/manrope';
import {loadPage} from './demo';
import {Chat} from './widget/components/Chat';
import {Host} from './components/Host';
import './widget/styles.css';
import './styles/host.css';

const page = loadPage(window.location.pathname.replace(/\/+$/, '') || '/');
const narrowScreen = window.matchMedia('(max-width: 600px)');
if (page && page.key !== 'home') document.title = `${page.label} · AU Sahayak Demo`;

function Demo() {
  const [open, setOpen] = useState(() => sessionStorage.getItem('au-assistant-open') === '1');
  const [question, setQuestion] = useState('');
  const [mobile, setMobile] = useState(narrowScreen.matches);
  const launch = useCallback(() => { sessionStorage.setItem('au-assistant-open', '1'); setOpen(true); }, []);
  const minimize = useCallback(() => { sessionStorage.removeItem('au-assistant-open'); setOpen(false); }, []);
  const closeChat = useCallback(() => { minimize(); setQuestion(''); }, [minimize]);
  useEffect(() => {
    const update = () => setMobile(narrowScreen.matches);
    narrowScreen.addEventListener('change', update);
    return () => narrowScreen.removeEventListener('change', update);
  }, []);
  if (!page) return <main className="site-wrap site-status">
    <h1>Page not found</h1><p><a href="/">Return to AU Sahayak</a></p>
  </main>;
  return <>
    <Host page={page} inert={open && mobile}
      openFees={() => { setQuestion('Aur charges?'); launch(); }}
      openSupport={launch}/>
    <Chat page={page} open={open} close={closeChat} minimize={minimize} mobile={mobile}
      initialQuestion={question} launch={launch}/>
  </>;
}

const root = createRoot(document.getElementById('root')!);
if (location.pathname.replace(/\/+$/, '') === '/admin') {
  document.title = 'Staff workspace · AU Sahayak';
  void import('./Admin').then(({Admin}) => root.render(<Admin/>));
} else root.render(<Demo/>);
