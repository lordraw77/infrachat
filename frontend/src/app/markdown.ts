// Minimal markdown: everything is escaped before any transformation.
export const esc = (s: string): string =>
  s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!));

function inline(s: string): string {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
}

export function md(src: string): string {
  const out: string[] = [];
  const lines = src.replace(/\r/g, '').split('\n');
  let i = 0;
  const isRow = (l: string) => /^\s*\|.*\|\s*$/.test(l);
  const isLi = (l: string) => /^\s*([-*]|\d+\.)\s+/.test(l);
  while (i < lines.length) {
    const l = lines[i];
    if (/^```/.test(l)) {
      const b: string[] = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) b.push(lines[i++]);
      i++;
      out.push('<pre><code>' + esc(b.join('\n')) + '</code></pre>');
      continue;
    }
    if (isRow(l) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const row = (r: string) => r.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
      const head = row(l);
      i += 2;
      const body: string[][] = [];
      while (i < lines.length && isRow(lines[i])) body.push(row(lines[i++]));
      out.push('<table><thead><tr>' + head.map(c => '<th>' + inline(c) + '</th>').join('') + '</tr></thead><tbody>' +
        body.map(r => '<tr>' + r.map(c => '<td>' + inline(c) + '</td>').join('') + '</tr>').join('') + '</tbody></table>');
      continue;
    }
    const h = l.match(/^(#{1,4})\s+(.*)/);
    if (h) { out.push(`<p><strong>${inline(h[2])}</strong></p>`); i++; continue; }
    if (isLi(l)) {
      const num = /^\s*(\d+)\./.exec(l);
      const it: string[] = [];
      while (i < lines.length && isLi(lines[i])) it.push(lines[i++].replace(/^\s*([-*]|\d+\.)\s+/, ''));
      const t = num ? 'ol' : 'ul';
      // keep the numbering of steps separated by code blocks (1. … ``` … ``` 2. …)
      const start = num && +num[1] > 1 ? ` start="${+num[1]}"` : '';
      out.push(`<${t}${start}>` + it.map(x => '<li>' + inline(x) + '</li>').join('') + `</${t}>`);
      continue;
    }
    if (!l.trim()) { i++; continue; }
    // Always consume the current line: while streaming it can look like a table row that is still
    // incomplete, which none of the branches above accept (it used to loop forever and freeze the page).
    const p: string[] = [lines[i++]];
    while (i < lines.length && lines[i].trim() && !/^(```|#{1,4}\s|\s*([-*]|\d+\.)\s|\s*\|)/.test(lines[i])) p.push(lines[i++]);
    out.push('<p>' + inline(p.join('\n')).replace(/\n/g, '<br>') + '</p>');
  }
  return out.join('');
}
