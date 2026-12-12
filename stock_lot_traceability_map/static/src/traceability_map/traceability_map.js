/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { Layout } from "@web/search/layout";
import { AutoComplete } from "@web/core/autocomplete/autocomplete";

const NODE_W = 190;
const NODE_H = 72;
const CENTER_H = 262;
const COL_GAP = 70;
const ROW_GAP = 18;
const PAD = 24;
const HEADER = 28;

export class LotTraceabilityMap extends Component {
    static template = "stock_lot_traceability_map.Map";
    static props = ["*"];
    static components = { Layout, AutoComplete };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        const action = this.props.action || {};
        const params = action.params || {};
        this.state = useState({
            lotId: params.lot_id || (action.context && action.context.active_id) || false,
            loading: false,
            summary: null,
            nodes: {},
            edges: {},
            expanded: {}, // nodeId -> {nodes: [...], edges: [...]}
            trail: [], // các ô đã mở rộng, theo thứ tự
            history: [], // các lô từng làm trung tâm
            showInternal: true,
            zoom: 1,
            flash: {},
        });
        onWillStart(() => this.load());
    }

    get options() {
        return { show_internal: this.state.showInternal };
    }

    get centerId() {
        return `lot_${this.state.lotId}`;
    }

    async load() {
        if (!this.state.lotId) {
            return;
        }
        this.state.loading = true;
        try {
            const res = await this.orm.call("stock.lot", "get_traceability_map", [this.state.lotId], {
                options: this.options,
            });
            this.state.nodes = {};
            this.state.edges = {};
            this.state.expanded = {};
            this.state.trail = [];
            this.state.summary = res.summary;
            this._merge(res);
            if (this.env.config && this.env.config.setDisplayName) {
                this.env.config.setDisplayName(_t("Sơ đồ truy xuất") + ": " + res.summary.lot_name);
            }
        } finally {
            this.state.loading = false;
        }
    }

    _merge(res) {
        const added = { nodes: [], edges: [] };
        for (const node of res.nodes) {
            if (!this.state.nodes[node.id]) {
                this.state.nodes[node.id] = node;
                added.nodes.push(node.id);
            }
        }
        for (const edge of res.edges) {
            if (!this.state.edges[edge.id]) {
                this.state.edges[edge.id] = edge;
                added.edges.push(edge.id);
            }
        }
        return added;
    }

    // ------------------------------------------------------------------
    // Mở rộng / thu gọn
    // ------------------------------------------------------------------
    async onToggleExpand(node) {
        if (this.state.expanded[node.id]) {
            this._collapse(node.id);
            return;
        }
        const res = await this.orm.call(
            "stock.lot",
            "get_traceability_expand",
            [node.res_id, node.expandable],
            { options: this.options }
        );
        const added = this._merge(res);
        this.state.expanded[node.id] = added;
        this.state.trail.push({ id: node.id, title: node.title });
        if (!added.nodes.length) {
            this.notification.add(_t("Không có dữ liệu thêm cho lô này."), { type: "info" });
            return;
        }
        this.state.flash = Object.fromEntries(added.nodes.map((id) => [id, true]));
        setTimeout(() => {
            this.state.flash = {};
        }, 2500);
        setTimeout(() => {
            const el = document.querySelector(`[data-node-id="${added.nodes[added.nodes.length - 1]}"]`);
            if (el) {
                el.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "center" });
            }
        }, 50);
    }

    _collapse(nodeId) {
        const added = this.state.expanded[nodeId];
        if (!added) {
            return;
        }
        for (const id of added.nodes) {
            if (this.state.expanded[id]) {
                this._collapse(id);
            }
        }
        for (const id of added.edges) {
            delete this.state.edges[id];
        }
        for (const id of added.nodes) {
            delete this.state.nodes[id];
        }
        delete this.state.expanded[nodeId];
        this.state.trail = this.state.trail.filter((t) => t.id !== nodeId && this.state.nodes[t.id]);
    }

    // ------------------------------------------------------------------
    // Điều hướng
    // ------------------------------------------------------------------
    onNodeClick(node) {
        if (node.kind === "lot" && !node.center) {
            this.switchCenter(node.res_id);
        } else {
            this.openRecord(node);
        }
    }

    openRecord(node) {
        if (!node.res_model || !node.res_id) {
            return;
        }
        // Mở chứng từ ở tab mới, giữ nguyên sơ đồ đang xem
        const url = `/web#model=${encodeURIComponent(node.res_model)}&id=${node.res_id}&view_type=form`;
        window.open(url, "_blank", "noopener");
    }

    async switchCenter(lotId) {
        if (this.state.summary) {
            this.state.history.push({ id: this.state.lotId, name: this.state.summary.lot_name });
        }
        this.state.lotId = lotId;
        await this.load();
    }

    // ------------------------------------------------------------------
    // Tìm lô theo số lô
    // ------------------------------------------------------------------
    get lotSources() {
        return [{ options: (term) => this.searchLots(term) }];
    }

    async searchLots(term) {
        const lots = await this.orm.searchRead(
            "stock.lot",
            [["name", "ilike", (term || "").trim()], ["product_id.tracking", "!=", "none"]],
            ["name", "product_id"],
            { limit: 8, order: "name" }
        );
        return lots.map((lot) => ({
            label: `${lot.name} — ${lot.product_id[1]}`,
            lotId: lot.id,
        }));
    }

    onLotSelect(option) {
        if (option && option.lotId && option.lotId !== this.state.lotId) {
            this.switchCenter(option.lotId);
        }
    }

    onBack() {
        if (this.state.history.length) {
            this.onHistoryClick(this.state.history.length - 1);
        }
    }

    async onHistoryClick(index) {
        const item = this.state.history[index];
        this.state.history = this.state.history.slice(0, index);
        this.state.lotId = item.id;
        await this.load();
    }

    // ------------------------------------------------------------------
    // Bộ lọc / thanh công cụ
    // ------------------------------------------------------------------
    onToggleInternal(ev) {
        this.state.showInternal = ev.target.checked;
        this.load();
    }

    zoom(delta) {
        this.state.zoom = Math.min(1.6, Math.max(0.4, Math.round((this.state.zoom + delta) * 10) / 10));
    }

    // ------------------------------------------------------------------
    // Bố cục
    // ------------------------------------------------------------------
    nodeClass(node) {
        return [
            "o_lt_node",
            `o_lt_${node.kind}`,
            node.center ? "o_lt_center" : "",
            node.cancelled ? "o_lt_cancelled" : "",
            node.expandable && !node.center ? "o_lt_expandable" : "",
            this.state.expanded[node.id] ? "o_lt_expanded" : "",
            this.state.flash[node.id] ? "o_lt_flash" : "",
        ].join(" ");
    }

    get layout() {
        const nodes = Object.values(this.state.nodes);
        const edges = Object.values(this.state.edges);
        const centerId = this.centerId;
        const col = { [centerId]: 0 };

        // Cột: hạ lưu = đường dài nhất từ lô trung tâm, thượng lưu = cột âm.
        for (let i = 0; i <= nodes.length; i++) {
            let changed = false;
            for (const e of edges) {
                const a = col[e.from];
                const b = col[e.to];
                if (a !== undefined && a >= 0 && e.to !== centerId && (b === undefined || (b > 0 && b < a + 1))) {
                    col[e.to] = a + 1;
                    changed = true;
                } else if (
                    b !== undefined && b <= 0 && e.from !== centerId &&
                    (a === undefined || (a < 0 && a > b - 1))
                ) {
                    col[e.from] = b - 1;
                    changed = true;
                }
            }
            if (!changed) {
                break;
            }
        }

        const byCol = {};
        for (const n of nodes) {
            const c = col[n.id];
            if (c !== undefined) {
                (byCol[c] = byCol[c] || []).push(n);
            }
        }
        const cols = Object.keys(byCol).map(Number).sort((x, y) => x - y);
        if (!cols.length) {
            return { nodes: [], edges: [], headers: [], width: 0, height: 0 };
        }
        const minCol = cols[0];
        const maxCol = cols[cols.length - 1];
        const pos = {};
        const order = [
            ...cols.filter((c) => c === 0),
            ...cols.filter((c) => c > 0),
            ...cols.filter((c) => c < 0).sort((x, y) => y - x),
        ];
        let height = 0;
        for (const c of order) {
            const list = byCol[c];
            const anchorY = (n) => {
                const ys = edges
                    .filter((e) => (c > 0 ? e.to === n.id : e.from === n.id))
                    .map((e) => pos[c > 0 ? e.from : e.to])
                    .filter(Boolean)
                    .map((p) => (p.h > NODE_H ? null : p.y))
                    .filter((y) => y !== null);
                return ys.length ? Math.min(...ys) : 0;
            };
            if (c !== 0) {
                list.sort((a, b) => anchorY(a) - anchorY(b));
            }
            let y = PAD + HEADER;
            for (const n of list) {
                const h = n.center ? CENTER_H : NODE_H;
                const top = c !== 0 ? Math.max(y, anchorY(n)) : y;
                pos[n.id] = { x: PAD + (c - minCol) * (NODE_W + COL_GAP), y: top, w: NODE_W, h };
                y = top + h + ROW_GAP;
            }
            height = Math.max(height, y);
        }

        const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
        const layoutEdges = edges
            .filter((e) => pos[e.from] && pos[e.to])
            .map((e) => {
                const a = pos[e.from];
                const b = pos[e.to];
                const x1 = a.x + a.w;
                const x2 = b.x - 2;
                let y1 = a.y + a.h / 2;
                let y2 = b.y + b.h / 2;
                if (a.h > NODE_H) {
                    y1 = clamp(y2, a.y + 16, a.y + a.h - 16);
                }
                if (b.h > NODE_H) {
                    y2 = clamp(y1, b.y + 16, b.y + b.h - 16);
                }
                const dx = Math.max(20, (x2 - x1) / 2);
                return { id: e.id, d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}` };
            });

        const headers = cols.map((c) => ({
            key: c,
            x: PAD + (c - minCol) * (NODE_W + COL_GAP),
            label: c === 0 ? _t("Lô đang xem") : c < 0 ? _t("Nguồn gốc") : _t("Đầu ra"),
        }));

        return {
            nodes: nodes.filter((n) => pos[n.id]).map((n) => ({ ...n, ...pos[n.id] })),
            edges: layoutEdges,
            headers,
            width: PAD * 2 + (maxCol - minCol + 1) * (NODE_W + COL_GAP) - COL_GAP,
            height: height + PAD,
            nodeW: NODE_W,
        };
    }
}

registry.category("actions").add("stock_lot_traceability_map", LotTraceabilityMap);
