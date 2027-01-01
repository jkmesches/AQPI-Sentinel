// What the pages change on a deployment that doesn't read radarca: the FAQ's
// answers, the products marked as not updating, and the silence choices.

/** Every string inside a value. */
function strings(value) {
  if (typeof value === 'string') return [value];
  if (value && typeof value === 'object') return Object.values(value).flatMap(strings);
  return [];
}

export function runTests({
  faqFor, FAQ_LIMITS, unhealthyProducts, presetsFor, presetForValue, releasesFor
}) {
  let failed = 0;
  const check = (label, ok, detail = '') => {
    console.log(`  ${ok ? 'ok  ' : 'FAIL'}  ${label}${ok || !detail ? '' : ` (${detail})`}`);
    if (!ok) failed += 1;
  };
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const withRadarca = faqFor(true);
  const without = faqFor(false);

  const questions = (faq) => JSON.stringify(faq.map((f) => [f.id, f.q]));
  const names = (s) => /radarca|display tier/i.test(s);
  check('both ask the same questions in the same order',
    questions(withRadarca) === questions(without));
  check('no question is left without an answer', without.every((f) => f.blocks.length > 0));

  const naming = without.filter((f) => strings([f.q, f.blocks]).some(names));
  check('no answer names radarca', naming.length === 0, naming.map((f) => f.id).join(', '));
  check('no limit names radarca', !FAQ_LIMITS.some(names));

  const changed = without.filter((f, i) => f.blocks !== withRadarca[i].blocks);
  check('each replaced answer belongs to a question', changed.length === 7, `${changed.length}`);
  check('the full version still explains radarca',
    withRadarca.some((f) => strings(f.blocks).some((s) => s.includes('radarca'))));

  const row = (target, status) => ({ target, status });
  check('the files decide where radarca is not read',
    same(unhealthyProducts({ LB1: [row('a', 'fail'), row('b', 'pass'), row('c', 'error')] }),
      { a: 'fail', c: 'error' }));
  check('radarca decides where it is read',
    same(unhealthyProducts({
      L1: [row('a', 'pass'), row('b', 'fail')], LB1: [row('a', 'fail'), row('b', 'pass')]
    }), { b: 'fail' }));
  check('a product only the files cover is still marked',
    same(unhealthyProducts({ L1: [row('a', 'pass')], LB1: [row('d', 'fail')] }), { d: 'fail' }));
  check('nothing is marked before the rows load', same(unhealthyProducts(undefined), {}));

  const stage = (has, key) => presetsFor(has).find((p) => p.key === key).matchers.stage;
  check('the silence choices name stages that exist',
    same([stage(true, 'all_radars'), stage(true, 'all_products')], ['L2', 'L1'])
    && same([stage(false, 'all_radars'), stage(false, 'all_products')], ['LB2', 'LB1']));
  const chosen = (value) => presetForValue(value, presetsFor(false));
  check('a saved silence shows the choice it came from',
    chosen({}) === 'all' && chosen({ stage: 'LB2' }) === 'all_radars'
    && chosen({ stage: 'L0' }) === 'all_website');
  check('a silence of a removed stage is not shown as "All radars"',
    chosen({ stage: 'L2' }) === 'custom' && chosen({ target: 'XEBY' }) === 'custom'
    && chosen({ stage: 'LB2', target: 'XEBY' }) === 'custom');

  const onXqpi = releasesFor('xqpi');
  check('XQPI\'s changelog leaves out what only AQPI has',
    !strings(onXqpi).some((s) => /radarca|cosmos|gauge|dams|c-band|x-band|composite/i.test(s)));
  check('no release is shown without notes',
    onXqpi.every((r) => r.notes.length > 0) && onXqpi.length < releasesFor('aqpi').length);
  check('a deployment that can\'t be told apart gets all of the notes',
    same(releasesFor('unknown'), releasesFor('aqpi')));

  console.log(failed ? `${failed} failed` : 'all passed');
  return failed ? 1 : 0;
}
