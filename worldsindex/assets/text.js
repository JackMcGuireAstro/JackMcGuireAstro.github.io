// Some catalogues write accented letters and signs as HTML codes ("Gajdo&scaron;", "&#x10D;"). The release keeps
// them as published; a page shows the letter. Pure functions: no DOM.
const LATIN1 = 'nbsp iexcl cent pound curren yen brvbar sect uml copy ordf laquo not shy reg macr deg plusmn sup2 sup3 acute micro para middot cedil sup1 ordm raquo frac14 frac12 frac34 iquest Agrave Aacute Acirc Atilde Auml Aring AElig Ccedil Egrave Eacute Ecirc Euml Igrave Iacute Icirc Iuml ETH Ntilde Ograve Oacute Ocirc Otilde Ouml times Oslash Ugrave Uacute Ucirc Uuml Yacute THORN szlig agrave aacute acirc atilde auml aring aelig ccedil egrave eacute ecirc euml igrave iacute icirc iuml eth ntilde ograve oacute ocirc otilde ouml divide oslash ugrave uacute ucirc uuml yacute thorn yuml';
const NAMED = new Map([...LATIN1.split(' ').map((name, i) => [name, String.fromCharCode(160 + i)]),
  ['amp', '&'], ['lt', '<'], ['gt', '>'], ['quot', '"'], ['apos', "'"], ['scaron', 'š'], ['Scaron', 'Š'], ['oelig', 'œ'], ['OElig', 'Œ'], ['Yuml', 'Ÿ'], ['ndash', '–'], ['mdash', '—'], ['lsquo', '‘'], ['rsquo', '’'], ['ldquo', '“'], ['rdquo', '”'], ['oplus', '⊕'], ['odot', '⊙']]);
const letter = (code, whole) => (code > 31 && code < 0x110000 && !(code >= 0xd800 && code < 0xe000) ? String.fromCodePoint(code) : whole);

// Text as a reader should see it. One pass: "&amp;lt;" becomes "&lt;", never "<". Unknown codes stay as they are.
export function plainText(value) {
  return String(value ?? '').replace(/&(?:#(\d{1,7})|#[xX]([0-9a-fA-F]{1,6})|([a-zA-Z][a-zA-Z0-9]{1,7}));/g, (whole, decimal, hex, name) => (
    decimal ? letter(Number(decimal), whole) : hex ? letter(parseInt(hex, 16), whole) : NAMED.get(name) ?? whole));
}
// The same text made safe inside HTML. Decoding comes first, so a decoded "<" is escaped like any other.
// A link address from catalogue text: only http and https, escaped for an attribute; anything else gives null
// and the caller shows plain text (review C item 6: a javascript: address in a reference field would otherwise become a link).
export function safeHref(value) {
  try { const url = new URL(plainText(value)); return ['https:', 'http:'].includes(url.protocol) ? escapeText(url.href) : null; } catch { return null; }
}
export function escapeText(value) {
  return plainText(value).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
