// The stream gauge popup: what names the gauge, and what it shows without observations.
//
// Run:  node validation_tests/js/run_map_gauge_popup.mjs

const HOUR = 3600000;
const T0 = Date.UTC(2027, 0, 1, 6);

/** A reply with one value an hour from T0, in the shape the backend returns. */
function reply(comid, values) {
  const label = (i) => new Date(T0 + i * HOUR).toISOString()
    .replace(/T(\d\d):(\d\d).*/, '-$1$2');
  return { headers: ['COMID', ...values.map((_, i) => label(i))], values: [comid, ...values] };
}

export function runTests(mod) {
  const { gaugeTitleHtml, gaugePopupHtml, gaugeFlowHtml, hasForecast } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  const text = (html) => html.replace(/<[^>]*>/g, '|').replace(/\|+/g, '|');

  console.log('the title names the location and the COMID:');
  const named = gaugeTitleHtml({ comid: '8941685', name: 'Truckee River at Farad', siteNo: '1' });
  check('the name comes first', text(named) === '|Truckee River at Farad|COMID 8941685 · USGS 1|',
    text(named));
  check('without a name, the COMID is the title',
    text(gaugeTitleHtml({ comid: '8941685', name: '' })) === '|COMID 8941685|');
  check('without a site number, only the COMID follows',
    text(gaugeTitleHtml({ comid: '8941685', name: 'Farad' })) === '|Farad|COMID 8941685|');
  const hostile = gaugeTitleHtml({ comid: '<b>', name: '<img src=x>', siteNo: '"&' });
  check('markup in the list is escaped', !/<img|<b>/.test(hostile), hostile);

  console.log('\nthe popup says when a gauge has a forecast alone:');
  const without = gaugePopupHtml({ comid: '1' }, false);
  check('without observations it says so', without.includes('no recent observations'));
  check('...and still has a place for the chart', without.includes('data-slot="chart"'));
  check('with observations it says nothing',
    !gaugePopupHtml({ comid: '1' }, true).includes('no recent'));
  check('a tidal gauge says what its forecast lacks',
    gaugePopupHtml({ comid: '1', tidal: true }, true).includes('leaves out the tide')
    && !gaugePopupHtml({ comid: '1', tidal: true, kind: 'canal' }, true).includes('the tide')
    && !gaugePopupHtml({ comid: '1', tidal: false }, true).includes('tid'));

  console.log('\nthe popup says how the flow compares with the usual one:');
  {
    const gauge = { comid: '1', name: 'Farad', flowClass: 'much_above',
      rank: '92nd percentile for January 1', seenAt: T0 };
    const HOUR_LATER = T0 + HOUR;
    check('by its class and its percentile', text(gaugePopupHtml(gauge, true, T0))
      .startsWith('|Farad|COMID 1|much above normal|92nd percentile for January 1|'),
      text(gaugePopupHtml(gauge, true, T0)));
    check('for an hour after the list was fetched',
      gaugePopupHtml(gauge, true, HOUR_LATER).includes('much above')
      && !/above|percentile/.test(gaugePopupHtml(gauge, true, HOUR_LATER + 1)));
    const plain = gaugePopupHtml({ comid: '1', name: 'Farad' }, true, T0);
    check('a gauge without a class looks as it did', !/normal|percentile|<div><\/div>/.test(plain)
      && plain === gaugePopupHtml({ comid: '1', name: 'Farad', flowClass: '', rank: '',
        seenAt: T0 }, true, T0));
    check('an unknown class says nothing',
      gaugePopupHtml({ ...gauge, flowClass: 'flood' }, true, T0) === plain);
    check('markup in the percentile is escaped',
      !gaugePopupHtml({ ...gauge, rank: '<img src=x>' }, true, T0).includes('<img'));
  }

  console.log('\nthe river\'s forecast is only for gauges on the river:');
  for (const kind of ['canal', 'reservoir', 'release']) {
    const gauge = { comid: '1', kind };
    const html = gaugePopupHtml(gauge, false);
    check(`a ${kind} gauge has no forecast and says why`,
      !hasForecast(gauge) && html.includes("river's forecast isn't shown"), text(html));
    check('...and no chart, unless it has observations',
      !html.includes('data-slot') && gaugePopupHtml(gauge, true).includes('data-slot'));
  }
  check('a river gauge has one, and so does one of no known kind',
    ['river', '', undefined, 'toString'].every((kind) => hasForecast({ comid: '1', kind })));

  console.log('\nthe flow:');
  const now = T0 + HOUR;
  const fcst = reply('1', [1, 2, 3]);
  const alone = gaugeFlowHtml(fcst, undefined, now);
  check('a forecast alone is drawn', alone.includes('class="gc-fcst"'));
  check('...with no observed line, legend, or label', !/observed/.test(text(alone))
    && !alone.includes('gl-obs') && alone.includes('aria-label="forecast flow'), text(alone));
  check('...and no note about missing observations', !alone.includes('no observations for'));
  const empty = {
    headers: reply('1', [1, 2]).headers, values: ['1', '', ''], status: 'no_observations'
  };
  const silent = 'no observations in the last 24 h';
  check('a gauge that sent nothing is said to be silent',
    gaugeFlowHtml(fcst, empty, now).includes(silent));
  for (const failed of [null, { headers: ['COMID'], values: ['1'], status: 'unavailable' }]) {
    const html = gaugeFlowHtml(fcst, failed, now);
    check('a file that could not be read is not blamed on the gauge',
      html.includes('observations unavailable') && !html.includes(silent));
    check('a missing forecast is named too',
      gaugeFlowHtml(failed, reply('1', [1, 2]), now).includes('forecast unavailable'));
  }
  check('nothing is called missing when it is there, or does not apply',
    !/unavailable|in the last 24 h/.test(alone + gaugeFlowHtml(fcst, reply('1', [1, 2]), now)
      + gaugeFlowHtml(undefined, reply('1', [1, 2]), now)));
  const canal = gaugeFlowHtml(undefined, reply('1', [1, 2]), now);
  check('observations alone are drawn', canal.includes('gc-obs"') && !/forecast/.test(canal));
  check('the unit is shown', text(alone).includes('m³/s'));
  const note = (values, tidal) =>
    gaugeFlowHtml(undefined, reply('1', values), now, tidal).includes('runs upstream');
  check('a tidal gauge says what below zero means', note([5, -600], true));
  check('...when it goes there', !note([5, 6], true));
  check('a canal that reads a hair below zero does not', !note([0, -0.028], false));
  const both = gaugeFlowHtml(fcst, reply('1', [1, 2]), now);
  check('both series are drawn', both.includes('gc-fcst"') && both.includes('gc-obs"'));
  check('a failed forecast and no observations reads as no data',
    text(gaugeFlowHtml(null, undefined, now)) === '|forecast:| |no data|',
    text(gaugeFlowHtml(null, undefined, now)));
  check('two failed replies are both listed',
    /forecast.*no data.*observed.*no data/.test(text(gaugeFlowHtml(null, null, now))));
  const odd = gaugeFlowHtml({ headers: ['COMID', '<i>'], values: ['1', '<u>'] }, undefined, now);
  check('markup in a reply is escaped', !/<i>|<u>/.test(odd), odd);

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall gauge popup assertions passed');
  return failures.length ? 1 : 0;
}
