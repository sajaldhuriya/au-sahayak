import type {Ref} from 'react';
import {officialUrl} from '../session/types';
import type {Citation} from '../session/types';
import {Icon} from '../components/Icon';

export function CitationDetails({citation, headingRef, back}: {
  citation: Citation; headingRef: Ref<HTMLHeadingElement>; back: () => void;
}) {
  const source = officialUrl(citation.sourceUrl);
  return <>
    <button className="back" onClick={back}><Icon name="BackPlum"/> Back to answer</button>
    <article className="response evidence">
      <span className="sample-tag">Official AU Bank source</span>
      <h2 ref={headingRef} tabIndex={-1}>{citation.title}</h2>
      {citation.excerpt && <><strong className="source-heading">What the source supports</strong>
        <p>{citation.excerpt}</p></>}
      {source && <a className="primary" href={source} target="_blank" rel="noopener noreferrer">Open official AU source ↗</a>}
    </article>
    <section className="response locator-card">
      <strong>Source locator</strong><p>{citation.locator}</p>
      {citation.documents?.map(document => {
        const url = officialUrl(document.url);
        return url && <a className="choice source-document" href={url} key={url} target="_blank" rel="noopener noreferrer">
          <Icon name="DocPlum"/> {document.label ?? document.title ?? 'Official PDF'} ↗
        </a>;
      })}
    </section>
  </>;
}
