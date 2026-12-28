// Letters for readers. Some catalogues write names as HTML codes ("Gajdo&scaron;"). Labels that a person reads
// (references, paper titles, host names, reasons) are published with the letters. A provider's own row values
// (records[].values) and every web address stay exactly as received. Nothing without a code is touched, so
// unchanged objects keep their bytes.
import { plainText } from '../worldsindex/assets/text.js';

const text = (value) => (typeof value === 'string' && value.includes('&') && !/^https?:/.test(value) ? plainText(value) : value);
function withText(object, key) {
  if (!object || typeof object !== 'object' || text(object[key]) === object[key]) return object;
  return { ...object, [key]: text(object[key]) };
}
function mapped(list, change) {
  if (!Array.isArray(list)) return list;
  const next = list.map(change);
  return next.some((item, i) => item !== list[i]) ? next : list;
}
const set = (object, key, value) => (value === object[key] ? object : { ...object, [key]: value });

/** One evidence record: reference label, per-value reference labels, document titles. */
export function readerRecord(record) {
  let out = typeof record.reference === 'string' ? withText(record, 'reference') : record.reference ? set(record, 'reference', withText(record.reference, 'label')) : record;
  if (out.references && !Array.isArray(out.references)) {
    const entries = Object.entries(out.references), next = entries.map(([key, value]) => [key, withText(value, 'label')]);
    if (next.some(([, value], i) => value !== entries[i][1])) out = { ...out, references: Object.fromEntries(next) };
  }
  return out.documents ? set(out, 'documents', mapped(out.documents, (item) => withText(item, 'title'))) : out;
}
/** One atlas object or catalogue row: its host name. */
export const readerObject = (object) => withText(object, 'hostName');
/** One conflict-set product: host name, reference labels, and the reasons for each displayed value. */
export function readerProduct(product) {
  let out = readerObject(product);
  if (out.references) out = set(out, 'references', mapped(out.references, (item) => withText(item, 'label')));
  if (!out.properties) return out;
  return set(out, 'properties', mapped(out.properties, (block) => (!block.selections ? block : set(block, 'selections', mapped(block.selections, (selection) => {
    const next = withText(withText(selection, 'rationale'), 'reason');
    return next.calculated?.inputs ? set(next, 'calculated', set(next.calculated, 'inputs', mapped(next.calculated.inputs, (input) => withText(input, 'reference')))) : next;
  })))));
}
