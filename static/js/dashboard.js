// Bills, spending chart and ezBookkeeping
let dashboardData = null;
let spendingAsTable = false;
let bookkeepingEnabled = null;

// Validated colour-blind-safe order; a category keeps its slot in every year
const SERIES = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'];
const OTHER_COLOR = '#8a8a8a';

// Date-only values must not shift with the time zone
function formatDay(iso) {
    if (!iso) return '-';
    const [y, m, d] = iso.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString(locale());
}

function monthName(index, style = 'short') {
    return new Date(2000, index, 1).toLocaleDateString(locale(), { month: style });
}

function paymentBadge(doc) {
    const styles = { paid: ['success', 'check-lg'], open: ['secondary', 'clock'], overdue: ['danger', 'exclamation-triangle'] };
    const style = styles[doc.payment_status];
    if (!style) return '';
    return `<span class="badge bg-${style[0]}"><i class="bi bi-${style[1]}"></i> ${t('status_' + doc.payment_status)}</span>`;
}

function translateDashboard() {
    document.getElementById('unpaid-title').textContent = t('bills_to_pay');
    document.getElementById('missing-title').textContent = t('missing_bills');
    document.getElementById('spending-title').textContent = t('spending');
    document.getElementById('spending-toggle').textContent = t('show_table');
    document.getElementById('cat-income-label').textContent = t('income_category');
    document.getElementById('match-title').textContent = t('match_title');
    document.getElementById('match-button').textContent = t('match_show');
    document.getElementById('match-intro').textContent = t('match_intro');
    checkBookkeeping().then(enabled => { document.getElementById('match-card').hidden = !enabled; });
}

function setupBillFilters() {
    const status = document.getElementById('status-filter');
    status.innerHTML = `<option value="">${t('all_statuses')}</option><option value="unpaid">${t('only_unpaid')}</option>`;
    document.getElementById('year-filter').innerHTML = `<option value="">${t('all_years')}</option>`;
    ['year-filter', 'status-filter'].forEach(id =>
        document.getElementById(id).addEventListener('change', () => loadDocuments()));
}

async function loadDashboard(year) {
    try {
        const selected = year || document.getElementById('spending-year').value;
        dashboardData = await API.get('/api/reports/dashboard' + (selected ? `?year=${selected}` : ''));
        renderBills();
        renderSpending();
    } catch (error) {
        console.error('Failed to load dashboard:', error);
    }
}

function renderBills() {
    const { unpaid, missing } = dashboardData;
    document.getElementById('unpaid-list').innerHTML = unpaid.map(doc => `
        <li class="list-group-item d-flex flex-wrap flex-sm-nowrap align-items-center gap-2">
            <a href="#" class="bill-name flex-grow-1 text-truncate" onclick="viewDocument(${doc.id}); return false;">${esc(doc.subcategory ? doc.subcategory.name : doc.original_filename)}</a>
            <span class="text-nowrap small">${formatDay(doc.due_date)}</span>
            ${paymentBadge(doc)}
            <strong class="text-nowrap">${formatMoney(doc.bill_value)}</strong>
            <button class="btn btn-sm btn-outline-success" onclick="markPaid(${doc.id})" title="${t('mark_paid')}" aria-label="${t('mark_paid')}"><i class="bi bi-check-lg"></i></button>
        </li>`).join('') || `<li class="list-group-item text-muted">${t('nothing_to_pay')}</li>`;
    document.getElementById('missing-list').innerHTML = missing.map(bill => `
        <li class="list-group-item d-flex justify-content-between gap-2">
            <span>${esc(bill.subcategory)} <small class="text-muted">${esc(bill.category)}</small></span>
            <span class="text-muted text-nowrap small">${t('expected_around')} ${formatDay(bill.expected)}</span>
        </li>`).join('') || `<li class="list-group-item text-muted">${t('nothing_missing')}</li>`;
}

async function markPaid(id) {
    try {
        await API.put(`/api/documents/${id}/update`, { paid_at: todayIso() });
        loadDashboard();
    } catch (error) {
        showToast(t('error') + ': ' + error.message, 'error');
    }
}

function toggleSpendingTable() {
    spendingAsTable = !spendingAsTable;
    document.getElementById('spending-toggle').textContent = t(spendingAsTable ? 'show_chart' : 'show_table');
    renderSpending();
}

function renderSpending() {
    const data = dashboardData.spending;
    const option = y => `<option value="${y}" ${y === data.year ? 'selected' : ''}>${y}</option>`;
    document.getElementById('spending-year').innerHTML = (data.years.length ? data.years : [data.year]).map(option).join('');
    const filter = document.getElementById('year-filter');
    const current = filter.value;
    filter.innerHTML = `<option value="">${t('all_years')}</option>` + data.years.map(y => `<option value="${y}">${y}</option>`).join('');
    filter.value = current;

    document.getElementById('spending-total').textContent = formatMoney(data.total);
    const change = data.previous_total ? Math.round((data.total / data.previous_total - 1) * 100) : null;
    document.getElementById('spending-compare').textContent = change === null ? '' :
        `${change > 0 ? '+' : ''}${change} % · ${t('same_period')} ${data.year - 1}: ${formatMoney(data.previous_total)}`;

    document.getElementById('income-total').textContent = data.income ? `${t('income')} ${data.year}: ${formatMoney(data.income)}` : '';

    const chart = document.getElementById('spending-chart');
    const table = document.getElementById('spending-table');
    chart.hidden = spendingAsTable;
    table.hidden = !spendingAsTable;
    if (!data.total) {
        chart.innerHTML = table.innerHTML = `<p class="text-muted">${t('no_spending')}</p>`;
        return;
    }
    renderSpendingChart(chart, data);
    renderSpendingTable(table, data);
}

function spendingSeries(data) {
    const series = data.categories.filter(c => c.slot !== null && c.slot < SERIES.length)
        .sort((a, b) => a.slot - b.slot).map(c => ({ name: c.name, months: c.months, color: SERIES[c.slot] }));
    const rest = data.categories.filter(c => c.slot === null || c.slot >= SERIES.length);
    if (rest.length) {
        series.push({ name: t('other_categories'), color: OTHER_COLOR,
            months: rest[0].months.map((_, m) => rest.reduce((sum, c) => sum + c.months[m], 0)) });
    }
    return series.filter(s => s.months.some(v => v > 0));
}

function niceStep(max) {
    const raw = max / 4;
    const power = 10 ** Math.floor(Math.log10(raw));
    return [1, 2, 2.5, 5, 10].map(f => f * power).find(step => step >= raw);
}

function renderSpendingChart(container, data) {
    const series = spendingSeries(data);
    const totals = Array.from({ length: 12 }, (_, m) => series.reduce((sum, s) => sum + s.months[m], 0));
    const width = Math.max(320, container.clientWidth || 800), height = 280;
    const left = 58, right = 8, top = 12, bottom = 26;
    const step = niceStep(Math.max(...totals));
    const max = Math.ceil(Math.max(...totals) / step) * step;
    const y = v => top + (height - top - bottom) * (1 - v / max);
    const band = (width - left - right) / 12;
    const bar = Math.min(24, band * 0.6);

    let svg = '';
    for (let v = 0; v <= max + step / 2; v += step) {
        svg += `<line x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}" stroke="#e6e6e6"/>
            <text x="${left - 8}" y="${y(v) + 4}" text-anchor="end">${formatMoney(v, 0)}</text>`;
    }
    totals.forEach((total, m) => {
        const x = left + band * m + (band - bar) / 2;
        const parts = series.filter(s => s.months[m] > 0);
        let base = 0;
        let marks = '';
        parts.forEach((s, i) => {
            const y0 = y(base), y1 = y(base + s.months[m]);
            base += s.months[m];
            const last = i === parts.length - 1;
            // 2px surface gap between segments, rounded only at the top end
            const h = Math.max(1, y0 - y1 - (last ? 0 : 2));
            const topY = y0 - h, r = last ? Math.min(4, h) : 0;
            marks += `<path fill="${s.color}" d="M${x},${y0}V${topY + r}Q${x},${topY} ${x + r},${topY}H${x + bar - r}Q${x + bar},${topY} ${x + bar},${topY + r}V${y0}Z"/>`;
        });
        svg += `<g class="spending-month" data-month="${m}" tabindex="0" role="img" aria-label="${monthName(m, 'long')}: ${formatMoney(total)}">
            <rect x="${left + band * m}" y="${top}" width="${band}" height="${height - top - bottom}" fill="transparent"/>${marks}
            <text x="${left + band * (m + 0.5)}" y="${height - 8}" text-anchor="middle">${monthName(m, band < 40 ? 'narrow' : 'short')}</text></g>`;
    });
    container.innerHTML = `
        <div class="spending-legend">${series.map(s => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join('')}</div>
        <svg viewBox="0 0 ${width} ${height}" width="100%" height="${height}">${svg}</svg>
        <div class="spending-tooltip" hidden></div>`;

    const tooltip = container.querySelector('.spending-tooltip');
    container.querySelectorAll('.spending-month').forEach(group => {
        const m = Number(group.dataset.month);
        const show = () => {
            const rows = series.filter(s => s.months[m] > 0).reverse();
            tooltip.innerHTML = `<strong>${monthName(m, 'long')} ${data.year}</strong>` +
                rows.map(s => `<div><i style="background:${s.color}"></i><span>${esc(s.name)}</span><b>${formatMoney(s.months[m])}</b></div>`).join('') +
                `<div class="sum"><span>${t('spending_total')}</span><b>${formatMoney(totals[m])}</b></div>` +
                (data.previous_months[m] ? `<div class="text-muted"><span>${data.year - 1}</span><b>${formatMoney(data.previous_months[m])}</b></div>` : '');
            tooltip.hidden = false;
            const scale = container.clientWidth / width;
            const center = (left + band * (m + 0.5)) * scale;
            const x = m < 6 ? center + 18 : center - tooltip.offsetWidth - 18;
            tooltip.style.left = `${Math.max(0, Math.min(x, container.clientWidth - tooltip.offsetWidth))}px`;
        };
        ['mouseenter', 'focus', 'click'].forEach(e => group.addEventListener(e, show));
        ['mouseleave', 'blur'].forEach(e => group.addEventListener(e, () => { tooltip.hidden = true; }));
    });
}

function renderSpendingTable(container, data) {
    const cell = v => `<td class="text-end">${v ? formatMoney(v) : '-'}</td>`;
    const totals = Array.from({ length: 12 }, (_, m) => data.categories.reduce((sum, c) => sum + c.months[m], 0));
    container.innerHTML = `
        <table class="table table-sm">
            <thead><tr><th>${t('category')}</th><th class="text-end">${data.year}</th><th class="text-end">${data.year - 1}</th></tr></thead>
            <tbody>${data.categories.map(c => `
                <tr class="table-light"><th>${esc(c.name)}</th>${cell(c.total)}${cell(c.subcategories.reduce((sum, s) => sum + s.previous, 0))}</tr>
                ${c.subcategories.map(s => `<tr><td class="ps-4">${esc(s.name)}</td>${cell(s.total)}${cell(s.previous)}</tr>`).join('')}`).join('')}
            </tbody>
        </table>
        <table class="table table-sm">
            <thead><tr><th>${t('month')}</th><th class="text-end">${data.year}</th><th class="text-end">${data.year - 1}</th></tr></thead>
            <tbody>${totals.map((v, m) => `<tr><td>${monthName(m, 'long')}</td>${cell(v)}${cell(data.previous_months[m])}</tr>`).join('')}</tbody>
        </table>`;
}

let resizeTimer = null;
window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { if (dashboardData) renderSpending(); }, 150);
});

// ---------- ezBookkeeping ----------

async function checkBookkeeping() {
    if (bookkeepingEnabled === null) {
        bookkeepingEnabled = (await API.get('/api/config').catch(() => ({}))).bookkeeping_enabled || false;
    }
    return bookkeepingEnabled;
}

// Shows which expense each bill would be attached to; nothing is sent to ezBookkeeping
async function loadMatchPreview() {
    const body = document.getElementById('match-body');
    const button = document.getElementById('match-button');
    button.disabled = true;
    body.textContent = t('loading');
    try {
        const data = await API.get('/api/reports/bookkeeping-preview');
        const expense = e => `<div>${formatDay(e.date)} · ${esc(e.description)} · <span class="text-nowrap">${formatMoney(e.amount)}</span></div>`;
        const group = (key, open) => `
            <details class="mb-3" ${open ? 'open' : ''}>
                <summary><strong>${t('match_' + key)} (${data[key].length})</strong> <span class="text-muted small">${t('match_' + key + '_help')}</span></summary>
                ${data[key].length ? `<div class="table-responsive match-table"><table class="table table-sm mb-0">
                    <thead><tr><th>${t('match_bill')}</th><th class="d-none d-md-table-cell">${t('document_date')}</th><th class="d-none d-md-table-cell">${t('due_date')}</th><th class="text-end">${t('match_amount')}</th><th>${t('match_expense')}</th></tr></thead>
                    <tbody>${data[key].map(row => `<tr>
                        <td><a href="#" onclick="viewDocument(${row.id}); return false;" title="${esc(row.filename)}">${esc(row.name)}</a><div class="d-md-none small text-muted">${formatDay(row.due_date || row.document_date)}</div></td>
                        <td class="d-none d-md-table-cell text-nowrap">${formatDay(row.document_date)}</td>
                        <td class="d-none d-md-table-cell text-nowrap">${formatDay(row.due_date)}</td>
                        <td class="text-end text-nowrap">${formatMoney(row.amount)}</td>
                        <td>${row.reason ? `<div class="text-muted small">${t('match_reason_' + row.reason)}</div>` : ''}
                            ${key === 'none' && row.expenses.length ? `<div class="text-muted small">${t('match_near')}</div>` : ''}
                            ${row.expenses.map(expense).join('') || '-'}</td>
                    </tr>`).join('')}</tbody></table></div>` : ''}
            </details>`;
        body.innerHTML = `<p class="text-muted">${t('match_readonly')} ${t('match_linked')}: ${data.linked}. ${t('match_no_amount')}: ${data.without_amount}.</p>` +
            group('check', true) + group('none', true) + group('clear', false);
    } catch (error) {
        body.textContent = t('error') + ': ' + error.message;
    } finally {
        button.disabled = false;
    }
}

async function renderBookkeeping(doc) {
    const area = document.getElementById('bookkeeping-area');
    if (!await checkBookkeeping() || currentDocumentId !== doc.id) return;
    area.innerHTML = doc.ezbookkeeping_id
        ? `<span class="badge bg-success"><i class="bi bi-link-45deg"></i> ${t('bookkeeping_linked')} #${esc(doc.ezbookkeeping_id)}</span>`
        : `<button class="btn btn-sm btn-outline-primary" onclick="findBookkeepingMatches(${doc.id})"><i class="bi bi-link-45deg"></i> ${t('bookkeeping_link')}</button>`;
}

async function findBookkeepingMatches(id) {
    const area = document.getElementById('bookkeeping-area');
    area.textContent = t('loading');
    try {
        const { matches, can_create } = await API.get(`/api/documents/${id}/bookkeeping`);
        area.innerHTML = `<p class="mb-1">${t(matches.length ? 'bookkeeping_choose' : 'bookkeeping_none')}</p>` +
            matches.map(m => `<button class="btn btn-sm btn-outline-primary me-1 mb-1" onclick="linkBookkeeping(${id}, '${esc(m.id)}')">
                ${formatDay(m.date)} · ${esc(m.description)} · ${formatMoney(m.amount)}</button>`).join('') +
            (can_create ? `<button class="btn btn-sm btn-outline-secondary mb-1" onclick="linkBookkeeping(${id}, null)">
                <i class="bi bi-plus"></i> ${t('bookkeeping_create')}</button>` : '');
    } catch (error) {
        area.textContent = t('error') + ': ' + error.message;
    }
}

async function linkBookkeeping(id, transactionId) {
    if (!transactionId && !confirm(t('bookkeeping_confirm'))) return;
    const area = document.getElementById('bookkeeping-area');
    area.querySelectorAll('button').forEach(button => { button.disabled = true; });
    try {
        const result = await API.post(`/api/documents/${id}/bookkeeping`, { transaction_id: transactionId });
        showToast(t(result.attached ? 'bookkeeping_done' : 'bookkeeping_no_attachment'), result.attached ? 'success' : 'error');
        document.getElementById('edit-paid-at').value = result.document.paid_at || '';
        renderBookkeeping(result.document);
        loadDashboard();
    } catch (error) {
        area.textContent = t('error') + ': ' + error.message;
    }
}
