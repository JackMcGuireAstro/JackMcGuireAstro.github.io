// Name search over the catalog index. Pure functions: no DOM, no network.
export function normalize(value) { return String(value ?? '').normalize('NFKD').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim(); }

// Constellation genitives and Greek letters as people write them → as the NASA archive writes them.
const CONSTELLATIONS = 'andromedae:and antliae:ant apodis:aps aquarii:aqr aquilae:aql arae:ara arietis:ari aurigae:aur bootis:boo caeli:cae camelopardalis:cam cancri:cnc capricorni:cap carinae:car cassiopeiae:cas centauri:cen cephei:cep ceti:cet chamaeleontis:cha circini:cir columbae:col comae:com corvi:crv crateris:crt crucis:cru cygni:cyg delphini:del doradus:dor draconis:dra equulei:equ eridani:eri fornacis:for geminorum:gem gruis:gru herculis:her horologii:hor hydrae:hya hydri:hyi indi:ind lacertae:lac leonis:leo leporis:lep librae:lib lupi:lup lyncis:lyn lyrae:lyr mensae:men microscopii:mic monocerotis:mon muscae:mus normae:nor octantis:oct ophiuchi:oph orionis:ori pavonis:pav pegasi:peg persei:per phoenicis:phe pictoris:pic piscium:psc puppis:pup pyxidis:pyx reticuli:ret sagittae:sge sagittarii:sgr scorpii:sco sculptoris:scl scuti:sct serpentis:ser sextantis:sex tauri:tau telescopii:tel trianguli:tri tucanae:tuc velorum:vel virginis:vir volantis:vol vulpeculae:vul';
const GREEK = 'alpha:alf beta:bet gamma:gam delta:del epsilon:eps zeta:zet theta:tet iota:iot kappa:kap lambda:lam omicron:omi sigma:sig upsilon:ups omega:ome';
const SHORT = new Map(`${CONSTELLATIONS} ${GREEK}`.split(' ').map((pair) => pair.split(':')));
const PHRASES = [['corona borealis', 'crb'], ['coronae borealis', 'crb'], ['corona australis', 'cra'], ['coronae australis', 'cra'], ['ursae majoris', 'uma'], ['ursae minoris', 'umi'], ['canis majoris', 'cma'], ['canis minoris', 'cmi'], ['canum venaticorum', 'cvn'], ['leonis minoris', 'lmi'], ['piscis austrini', 'psa'], ['trianguli australis', 'tra']];
const GREEK_LETTERS = { 'α': 'alpha', 'β': 'beta', 'γ': 'gamma', 'δ': 'delta', 'ε': 'epsilon', 'ζ': 'zeta', 'η': 'eta', 'θ': 'theta', 'ι': 'iota', 'κ': 'kappa', 'λ': 'lambda', 'μ': 'mu', 'ν': 'nu', 'ξ': 'xi', 'ο': 'omicron', 'π': 'pi', 'ρ': 'rho', 'σ': 'sigma', 'τ': 'tau', 'υ': 'upsilon', 'φ': 'phi', 'χ': 'chi', 'ψ': 'psi', 'ω': 'omega' };
export function archiveSpelling(value) {
  let text = ` ${normalize(String(value ?? '').normalize('NFC').toLowerCase().replace(/[α-ω]/g, (c) => `${GREEK_LETTERS[c] ?? c} `))} `;
  for (const [long, short] of PHRASES) text = text.replace(` ${long} `, ` ${short} `);
  return text.trim().split(' ').map((word) => SHORT.get(word) ?? word).join(' ');
}
const close = (text) => text.replaceAll(' ', '');

export function searchEntries(objects) {
  return objects.map((d) => {
    const name = normalize(d.name), host = normalize(d.hostName), ids = [...d.sourceObjectIds, ...(d.aliases || [])].map(normalize);
    return { d, name, host, ids, tokens: [name, host, ...ids].join(' ').split(' '), closed: new Set([name, archiveSpelling(d.name), ...ids].map(close)) };
  });
}
// "WASP-12b", "wasp12 b" and "WASP-12 b" are one name: compared without separators, in the archive's spelling.
function sameName(raw) { const a = close(normalize(raw)), b = close(archiveSpelling(raw)); return a.length > 2 ? (entry) => entry.closed.has(a) || entry.closed.has(b) : () => false; }

export function findMatches(entries, raw, limit = 40) {
  const query = normalize(raw);
  if (!query && !archiveSpelling(raw)) return [];
  const forms = [...new Set([query, archiveSpelling(raw)].filter(Boolean))].map((form) => [form, form.split(' ')]), same = sameName(raw), scored = [];
  for (const entry of entries) {
    const { d, name, host, ids, tokens } = entry;
    // The same name in another spelling counts as an exact match; the resolved page then comes before an unreviewed record
    // spelled as typed (seen in the 2026-12-28 release: 'HD 115404 Ac' is an unreviewed record, 'HD 115404 A c' the page).
    let best = same(entry) ? 0 : Infinity;
    for (const [form, terms] of forms) {
      if (!(name.includes(form) || host.includes(form) || ids.some((id) => id.includes(form)) || terms.every((term) => tokens.some((token) => token.startsWith(term))))) continue;
      let score = name === form ? 0 : ids.includes(form) ? 1 : name.startsWith(form) ? 2 : host === form ? 3 : host.startsWith(form) ? 4 : name.includes(form) ? 5 : 6;
      if (terms.at(-1)?.length === 1 && !name.endsWith(` ${terms.at(-1)}`)) score += 4;
      best = Math.min(best, score);
    }
    if (best < Infinity) scored.push([best, d.identityState === 'CANONICAL' ? 0 : d.identityState === 'RESOLVED' ? 1 : 2, d]);
  }
  scored.sort((a, b) => a[0] - b[0] || a[1] - b[1] || b[2].sourceIds.length - a[2].sourceIds.length || a[2].name.localeCompare(b[2].name));
  return scored.slice(0, limit).map(([, , d]) => d);
}

// The one object a full name or identifier means, or null. When an unreviewed record carries the same name as
// a resolved world, the resolved world is meant; the record itself is reached by its identifier or from the list.
export function exactMatch(raw, results) {
  const query = normalize(raw);
  const byId = results.filter((d) => d.sourceObjectIds.some((id) => normalize(id) === query));
  if (byId.length === 1) return byId[0];
  const literal = results.filter((d) => normalize(d.name) === query);
  const resolved = searchEntries(results).filter(sameName(raw)).map((entry) => entry.d).filter((d) => d.identityState === 'CANONICAL' || d.identityState === 'RESOLVED');
  if (resolved.length === 1) return resolved[0];
  if (literal.length === 1) return literal[0];
  const same = searchEntries(results).filter(sameName(raw));
  return !literal.length && same.length === 1 ? same[0].d : null;
}
