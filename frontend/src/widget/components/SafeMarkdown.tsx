import {Fragment} from 'react';
import {officialUrl} from '../session/types';

function inline(text: string) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)\s]+\)|https?:\/\/[^\s<]+)/gi).map((part, i) => {
    if (part.startsWith('**')) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (part.startsWith('`')) return <code key={i}>{part.slice(1, -1)}</code>;
    const match = part.match(/^\[([^\]]+)\]\(([^)]*)\)$/);
    const rawUrl = match?.[2] ?? (/^https?:\/\//i.test(part) ? part.replace(/[),.;]+$/, '') : '');
    const url = officialUrl(rawUrl);
    if (url) return <Fragment key={i}><a href={url} target="_blank" rel="noopener noreferrer">{match?.[1] ?? rawUrl}</a>
      {!match && part.slice(rawUrl.length)}</Fragment>;
    return match?.[1] ?? part;
  });
}

const cells = (row: string) => row.trim().replace(/^\||\|$/g, '').split('|').map(value => value.trim());

export function SafeMarkdown({text}: {text: string}) {
  const lines = text.split(/\r?\n/);
  const blocks = [];
  for (let i = 0; i < lines.length;) {
    const line = lines[i].trim();
    if (!line) { i++; continue; }
    const key = i++;
    const heading = line.match(/^#{1,6}\s+(.+)/);
    const item = line.match(/^(?:\d+\.|[-*])\s+(.+)/);
    if (heading) {
      blocks.push(<h4 key={key}>{inline(heading[1])}</h4>);
    } else if (item) {
      const ordered = /^\d+\./.test(line);
      const pattern = ordered ? /^\s*\d+\.\s+(.+)/ : /^\s*[-*]\s+(.+)/;
      const contents = [item[1]];
      while (i < lines.length) {
        const next = lines[i].match(pattern);
        if (!next) break;
        contents.push(next[1]);
        i++;
      }
      const List = ordered ? 'ol' : 'ul';
      blocks.push(<List key={key}>{contents.map((content, j) => <li key={j}>{inline(content)}</li>)}</List>);
    } else if (line.includes('|') && /^\s*\|?\s*:?-{3}/.test(lines[i] ?? '')) {
      const headers = cells(line);
      const rows = [];
      i++;
      while (lines[i]?.includes('|')) rows.push(cells(lines[i++]));
      blocks.push(<div className="table-scroll" key={key}><table>
        <thead><tr>{headers.map((value, j) => <th key={j} scope="col">{inline(value)}</th>)}</tr></thead>
        <tbody>{rows.map((row, j) => <tr key={j}>{row.map((value, k) => <td key={k}>{inline(value)}</td>)}</tr>)}</tbody>
      </table></div>);
    } else {
      blocks.push(<p key={key}>{inline(line)}</p>);
    }
  }
  return <div className="chat-markdown">{blocks}</div>;
}
