// Run with node tests/test_safari_bridge.js. No real Safari or JXA access.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../scripts/review_tabs.js'), 'utf8');
const tab = (title, fragment) => ({title, url: 'https://example.org/page?id=7#' + fragment});
const original = {window_id: 10, tabs: [tab('A', 'A'), tab('KEEP', 'KEEP'), tab('C', 'C')]};

function simulate(actual, expected, index, afterClose) {
    actual = JSON.parse(JSON.stringify(actual));
    let closures = 0;
    const window = {
        id: () => actual.window_id,
        tabs: () => actual.tabs.map((t, i) => ({
            name: () => t.title, url: () => t.url,
            close: () => { closures++; actual.tabs.splice(i, 1); if (afterClose) afterClose(actual); }
        }))
    };
    const context = {Application: () => ({running: () => true, windows: () => [window]})};
    vm.createContext(context);
    vm.runInContext(source, context);
    const result = JSON.parse(context.run(['close', JSON.stringify({inventory: expected, index})]));
    return {result, actual, closures};
}

let checked = 0;
const closed = simulate(original, original, 0);
assert.equal(closed.result.status, 'closed');
assert.equal(closed.closures, 1);
assert.deepEqual(closed.actual.tabs, original.tabs.slice(1));
checked++;

for (const changed of [
    {...original, window_id: 11},
    {...original, tabs: [tab('Navigated', 'OTHER'), ...original.tabs.slice(1)]},
    {...original, tabs: [tab('New title', 'A'), ...original.tabs.slice(1)]},
    {...original, tabs: [...original.tabs].reverse()}
]) {
    const test = simulate(changed, original, 0);
    assert.equal(test.result.status, 'changed');
    assert.equal(test.closures, 0);
    checked++;
}

const duplicates = {window_id: 10, tabs: [tab('A', 'A'), tab('Duplicate', 'A')]};
assert.equal(simulate(duplicates, duplicates, 0).result.status, 'duplicate');
assert.equal(simulate(duplicates, duplicates, 0).closures, 0);
checked++;

const last = {window_id: 10, tabs: [tab('A', 'A')]};
assert.equal(simulate(last, last, 0).closures, 0);
checked++;

const uncertain = simulate(original, original, 0, state => { state.tabs.reverse(); });
assert.equal(uncertain.result.status, 'uncertain');
assert.equal(uncertain.closures, 1);
checked++;
console.log(`${checked} Safari bridge cases passed with a simulated application.`);
