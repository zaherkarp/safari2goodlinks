// A fresh full-window comparison precedes every individual closure.
// Safari has no atomic compare-and-close API; concurrent edits remain a risk.
function run(argv) {
    const safari = Application('/Applications/Safari.app');
    function inventory() {
        if (!safari.running() || safari.windows().length === 0) return null;
        const w = safari.windows()[0];
        return {window_id: w.id(), tabs: w.tabs().map(t => ({
            title: t.name() || '', url: t.url() || ''
        }))};
    }
    function same(a, b) {
        return a && b && a.window_id === b.window_id && a.tabs.length === b.tabs.length &&
            a.tabs.every((t, i) => t.url === b.tabs[i].url && t.title === b.tabs[i].title);
    }
    if (argv[0] === 'query') return JSON.stringify(inventory());
    if (argv[0] !== 'close') throw new Error('Unknown review operation');
    const request = JSON.parse(argv[1]);
    const expected = request.inventory;
    const index = request.index;
    if (!same(inventory(), expected)) return JSON.stringify({status: 'changed'});
    if (!Number.isInteger(index) || index < 0 || index >= expected.tabs.length || expected.tabs.length <= 1)
        return JSON.stringify({status: 'keep'});
    const target = expected.tabs[index];
    if (expected.tabs.filter(t => t.url === target.url).length !== 1)
        return JSON.stringify({status: 'duplicate'});
    const window = safari.windows()[0];
    const tab = window.tabs()[index];
    if (window.id() !== expected.window_id || tab.url() !== target.url || tab.name() !== target.title)
        return JSON.stringify({status: 'changed'});
    tab.close();
    const after = inventory();
    const wanted = {window_id: expected.window_id, tabs: expected.tabs.filter((t, i) => i !== index)};
    return JSON.stringify({status: same(after, wanted) ? 'closed' : 'uncertain', inventory: after});
}
