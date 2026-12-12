from collections import defaultdict
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_is_zero, float_round
from odoo.tools.misc import format_date, formatLang


def _esc(text):
    """Escape '%' để dùng tên chứng từ trong template '... %s'."""
    return (text or '').replace('%', '%%')


class LotTraceGraph:
    """Dựng node/edge cho sơ đồ truy xuất lô, mỗi lần gọi chỉ 1 cấp."""

    def __init__(self, env, options=None):
        options = options or {}
        self.env = env
        self.show_internal = options.get('show_internal', True)
        self.date_from = fields.Date.to_date(options.get('date_from') or False)
        self.date_to = fields.Date.to_date(options.get('date_to') or False)
        self.nodes = {}
        self.edges = {}
        self._acc = defaultdict(float)  # node_id -> số lượng cộng dồn
        self._tpl = {}                  # node_id -> (template subtitle, product)
        self._mo_total = {}             # node_id MO -> (tổng NVL cùng sản phẩm, product)
        self._mo_returned = defaultdict(float)  # node_id MO -> số lượng đã trả lại kho

    # ------------------------------------------------------------------
    # Tiện ích
    # ------------------------------------------------------------------
    def _fmt(self, qty, product):
        uom = product.uom_id
        qty = float_round(qty, precision_rounding=uom.rounding)
        digits = 0 if float_is_zero(qty - round(qty), precision_digits=6) else 2
        return '%s %s' % (formatLang(self.env, qty, digits=digits), uom.name)

    @staticmethod
    def _qty(line):
        return line.product_uom_id._compute_quantity(
            line.quantity, line.product_id.uom_id, rounding_method='HALF-UP')

    @staticmethod
    def _kind(line):
        src_int = line.location_id.usage == 'internal'
        dst_int = line.location_dest_id.usage == 'internal'
        if src_int and dst_int:
            return 'internal'
        if dst_int:
            return 'in'
        if src_int:
            return 'out'
        return 'pass'  # vd: dropship NCC -> KH

    @staticmethod
    def _component_return_mo(move):
        """Lệnh SX mà move này trả nguyên liệu về (module mrp_cancel_return_components)."""
        if 'component_return_production_id' in move._fields:
            return move.component_return_production_id
        return False

    def _mo_down_node(self, mo, product):
        nid = 'mo_down_%s' % mo.id
        if nid not in self.nodes:
            self._node(nid, title=mo.name, res_model='mrp.production', res_id=mo.id,
                       cancelled=mo.state == 'cancel')
            raws = mo.move_raw_ids.filtered(
                lambda m: m.product_id == product and m.state == 'done')
            total = sum(m.product_uom._compute_quantity(m.quantity, product.uom_id) for m in raws)
            self._mo_total[nid] = (total, product)
        return nid

    @staticmethod
    def _doc(line):
        return line.picking_id or line.move_id

    @staticmethod
    def _doc_name(doc):
        return doc.name if doc._name != 'stock.move' else (doc.reference or doc.name)

    def _node(self, nid, **vals):
        if nid not in self.nodes:
            node = {
                'id': nid, 'kind': 'doc', 'title': '', 'subtitle': '', 'note': '',
                'res_model': False, 'res_id': False, 'expandable': False, 'center': False,
            }
            node.update(vals)
            self.nodes[nid] = node
        return nid

    def _add_qty(self, nid, qty, product, template):
        self._acc[nid] += qty
        self._tpl[nid] = (template, product)

    def _edge(self, src, dst):
        if src != dst:
            self.edges.setdefault((src, dst), {'id': '%s>%s' % (src, dst), 'from': src, 'to': dst})

    def _lines(self, lot, use_dates=True):
        domain = [('lot_id', '=', lot.id), ('state', '=', 'done')]
        if use_dates and self.date_from:
            domain.append(('date', '>=', fields.Datetime.to_datetime(self.date_from)))
        if use_dates and self.date_to:
            domain.append(('date', '<', fields.Datetime.to_datetime(self.date_to + timedelta(days=1))))
        return self.env['stock.move.line'].search(domain, order='date, id')

    def _quants(self, lot):
        return self.env['stock.quant'].search([
            ('lot_id', '=', lot.id), ('location_id.usage', '=', 'internal')])

    def _can_expand(self, lot, direction):
        Line = self.env['stock.move.line']
        base = [('lot_id', '=', lot.id), ('state', '=', 'done')]
        if direction == 'down':
            return bool(
                Line.search_count(base + [('location_id.usage', '=', 'internal')], limit=1)
                or self.env['stock.quant'].search_count([
                    ('lot_id', '=', lot.id), ('location_id.usage', '=', 'internal'),
                    ('quantity', '>', 0)], limit=1))
        return bool(Line.search_count(base + [
            ('location_dest_id.usage', '=', 'internal'),
            ('location_id.usage', '!=', 'internal')], limit=1))

    def lot_node(self, lot, center=False, expandable=False):
        expiry = getattr(lot, 'expiration_date', False)
        return self._node(
            'lot_%s' % lot.id, kind='lot', title=lot.name,
            subtitle=lot.product_id.display_name,
            note=_('HSD %s', format_date(self.env, expiry)) if expiry else '',
            res_model='stock.lot', res_id=lot.id, center=center, expandable=expandable)

    def result(self):
        for nid, (tpl, product) in self._tpl.items():
            self.nodes[nid]['subtitle'] = tpl % self._fmt(self._acc[nid], product)
        for nid, (total, product) in self._mo_total.items():
            node = self.nodes[nid]
            used = self._acc.get(nid, 0.0)
            returned = self._mo_returned.get(nid, 0.0)
            notes = []
            if node.get('cancelled'):
                notes.append(_('Đã huỷ'))
            if returned > 0:
                notes.append(_('Trả lại %s', self._fmt(returned, product)))
            if used and total - used > product.uom_id.rounding:
                notes.append(_('Dùng %(used)s / tổng %(total)s',
                               used=self._fmt(used, product), total=self._fmt(total, product)))
            node['note'] = ' · '.join(notes)
        return {'nodes': list(self.nodes.values()), 'edges': list(self.edges.values())}

    # ------------------------------------------------------------------
    # Nguồn gốc (upstream)
    # ------------------------------------------------------------------
    def trace_up(self, lot, root):
        product = lot.product_id
        for line in self._lines(lot):
            if self._kind(line) not in ('in', 'pass'):
                continue
            move, qty, src = line.move_id, self._qty(line), line.location_id
            doc = self._doc(line)

            if self._component_return_mo(move):
                # Trả NVL từ lệnh SX về kho: không phải nguồn gốc, hiển thị ở phía đầu ra.
                continue

            if move.production_id:
                mo = move.production_id
                nid = self._node('mo_up_%s' % mo.id, title=mo.name,
                                 res_model='mrp.production', res_id=mo.id)
                self._add_qty(nid, qty, product, _('Sản xuất %s'))
                self._edge(nid, root)
                comps = (line.consume_line_ids or mo.move_raw_ids.move_line_ids).filtered(
                    lambda l: l.state == 'done' and l.lot_id)
                for comp_lot in comps.lot_id:
                    lid = self.lot_node(comp_lot, expandable=self._can_expand(comp_lot, 'up') and 'up')
                    self._edge(lid, nid)
                continue

            if src.usage == 'supplier':
                po = move.purchase_line_id.order_id if 'purchase_line_id' in move._fields else False
                ref = po or doc
                partner = (po and po.partner_id) or line.picking_id.partner_id
                nid = self._node('in_%s_%s' % (ref._name, ref.id),
                                 title=partner.display_name or _('Nhà cung cấp'),
                                 res_model=ref._name, res_id=ref.id)
                self._add_qty(nid, qty, product, _esc(self._doc_name(ref)) + ' · %s')
            elif src.usage == 'customer':
                nid = self._node('ret_%s_%s' % (doc._name, doc.id), title=_('KH trả lại'),
                                 note=line.picking_id.partner_id.display_name or '',
                                 res_model=doc._name, res_id=doc.id)
                self._add_qty(nid, qty, product, _esc(self._doc_name(doc)) + ' · %s')
            elif src.usage == 'inventory':
                nid = self._node('inv_in_%s' % move.id, title=_('Kiểm kê'),
                                 note=format_date(self.env, line.date),
                                 res_model='stock.move', res_id=move.id)
                self._add_qty(nid, qty, product, _('Điều chỉnh +%s'))
            else:
                nid = self._node('src_%s_%s' % (doc._name, doc.id), title=src.display_name,
                                 res_model=doc._name, res_id=doc.id)
                self._add_qty(nid, qty, product, _esc(self._doc_name(doc)) + ' · %s')
            self._edge(nid, root)

    # ------------------------------------------------------------------
    # Đầu ra (downstream)
    # ------------------------------------------------------------------
    @staticmethod
    def _parent(root, transfers, location_id, date, strict=False):
        """Phiếu chuyển nội bộ gần nhất đưa hàng tới location_id trước thời điểm date."""
        best = None
        for t in transfers:
            if t['dst'] != location_id:
                continue
            if (t['date'] < date) if strict else (t['date'] <= date):
                if best is None or t['date'] >= best['date']:
                    best = t
        return best['nid'] if best else root

    def trace_down(self, lot, root):
        product = lot.product_id
        lines = self._lines(lot)

        # 1) Chuyển nội bộ
        transfers = []
        if self.show_internal:
            groups = {}
            for line in lines.filtered(lambda l: self._kind(l) == 'internal'):
                doc = self._doc(line)
                src, dst = line.location_id, line.location_dest_id
                key = (doc._name, doc.id, src.id, dst.id)
                if key not in groups:
                    nid = self._node('int_%s_%s_%s_%s' % key, title=self._doc_name(doc),
                                     res_model=doc._name, res_id=doc.id)
                    groups[key] = {'nid': nid, 'src': src.id, 'dst': dst.id, 'date': line.date}
                    tpl = '%s → %s · %%s' % (_esc(src.name), _esc(dst.name))
                else:
                    tpl = self._tpl[groups[key]['nid']][0]
                groups[key]['date'] = min(groups[key]['date'], line.date)
                self._add_qty(groups[key]['nid'], self._qty(line), product, tpl)
            transfers = list(groups.values())

        # 2) Trả nguyên liệu từ lệnh SX về kho: MO -> Trả NVL -> (vị trí nhận lại)
        for line in lines.filtered(
                lambda l: self._kind(l) == 'in' and self._component_return_mo(l.move_id)):
            move, qty = line.move_id, self._qty(line)
            mo_nid = self._mo_down_node(self._component_return_mo(move), product)
            self._mo_returned[mo_nid] += qty
            rid = self._node('cret_%s' % move.id, kind='return', title=_('Trả NVL'),
                             note=_('Về %s', line.location_dest_id.name),
                             res_model='stock.move', res_id=move.id)
            self._add_qty(rid, qty, product, _esc(move.reference or move.name) + ' · %s')
            self._edge(mo_nid, rid)
            transfers.append({'nid': rid, 'src': False, 'dst': line.location_dest_id.id,
                              'date': line.date})

        transfers.sort(key=lambda t: t['date'])
        for t in transfers:
            if t['src']:
                self._edge(self._parent(root, transfers, t['src'], t['date'], strict=True), t['nid'])

        # 3) Ra khỏi kho
        for line in lines.filtered(lambda l: self._kind(l) in ('out', 'pass')):
            move, qty, dst = line.move_id, self._qty(line), line.location_dest_id
            doc = self._doc(line)
            parent = (self._parent(root, transfers, line.location_id.id, line.date)
                      if self._kind(line) == 'out' else root)

            if move.raw_material_production_id:
                mo = move.raw_material_production_id
                nid = self._mo_down_node(mo, product)
                self._add_qty(nid, qty, product, _('Tiêu thụ %s'))
                self._edge(parent, nid)
                produced = (line.produce_line_ids or mo.move_finished_ids.move_line_ids).filtered(
                    lambda l: l.state == 'done' and l.lot_id)
                for fin_lot in produced.lot_id:
                    lid = self.lot_node(fin_lot, expandable=self._can_expand(fin_lot, 'down') and 'down')
                    self._edge(nid, lid)
                continue

            if dst.usage == 'customer':
                nid = self._node('out_%s_%s' % (doc._name, doc.id), title=self._doc_name(doc),
                                 res_model=doc._name, res_id=doc.id)
                self._add_qty(nid, qty, product, _('Giao %s'))
                partner = line.picking_id.partner_id
                if partner:
                    so = move.sale_line_id.order_id if 'sale_line_id' in move._fields else False
                    cid = self._node('cust_%s_%s' % (doc._name, doc.id), kind='partner',
                                     title=partner.display_name,
                                     subtitle=(so and so.name) or line.picking_id.origin or '',
                                     res_model=so._name if so else 'res.partner',
                                     res_id=so.id if so else partner.id)
                    self._edge(nid, cid)
            elif dst.scrap_location:
                scrap = move.scrap_id if 'scrap_id' in move._fields else False
                ref = scrap or doc
                nid = self._node('scrap_%s_%s' % (ref._name, ref.id), title=_('Phế liệu'),
                                 res_model=ref._name, res_id=ref.id)
                self._add_qty(nid, qty, product, _esc(ref.name if scrap else self._doc_name(doc)) + ' · %s')
            elif dst.usage == 'inventory':
                nid = self._node('inv_out_%s' % move.id, title=_('Kiểm kê'),
                                 note=format_date(self.env, line.date),
                                 res_model='stock.move', res_id=move.id)
                self._add_qty(nid, qty, product, _('Điều chỉnh -%s'))
            elif dst.usage == 'supplier':
                nid = self._node('rtv_%s_%s' % (doc._name, doc.id), title=_('Trả NCC'),
                                 note=line.picking_id.partner_id.display_name or '',
                                 res_model=doc._name, res_id=doc.id)
                self._add_qty(nid, qty, product, _esc(self._doc_name(doc)) + ' · %s')
            else:
                nid = self._node('dst_%s_%s' % (doc._name, doc.id), title=dst.display_name,
                                 res_model=doc._name, res_id=doc.id)
                self._add_qty(nid, qty, product, _esc(self._doc_name(doc)) + ' · %s')
            self._edge(parent, nid)

        # 4) Tồn kho hiện tại theo vị trí
        now = fields.Datetime.now()
        for quant in self._quants(lot).filtered(lambda q: q.quantity > 0):
            loc = quant.location_id
            nid = self._node('stock_%s_%s' % (lot.id, loc.id), kind='location', title=_('Tồn kho'),
                             res_model='stock.location', res_id=loc.id)
            self._add_qty(nid, quant.quantity, product, _esc(loc.name) + ' · %s')
            self._edge(self._parent(root, transfers, loc.id, now), nid)

        # MO chỉ xuất hiện qua phiếu trả (phiếu tiêu thụ nằm ngoài khoảng ngày lọc)
        targets = {e['to'] for e in self.edges.values()}
        for nid in self._mo_total:
            if nid not in targets:
                self._edge(root, nid)

    # ------------------------------------------------------------------
    # Cân đối
    # ------------------------------------------------------------------
    def summary(self, lot):
        product = lot.product_id
        qty_in = qty_out = qty_ret = 0.0
        for line in self._lines(lot, use_dates=False):
            kind = self._kind(line)
            if kind == 'in':
                if self._component_return_mo(line.move_id):
                    qty_ret += self._qty(line)
                else:
                    qty_in += self._qty(line)
            elif kind == 'out':
                qty_out += self._qty(line)
        on_hand = sum(self._quants(lot).mapped('quantity'))
        diff = qty_in + qty_ret - qty_out - on_hand
        expiry = getattr(lot, 'expiration_date', False)
        return {
            'lot_name': lot.name,
            'product': product.display_name,
            'expiry': format_date(self.env, expiry) if expiry else '',
            'qty_in': self._fmt(qty_in, product),
            'qty_out': self._fmt(qty_out - qty_ret, product),
            'qty_returned': self._fmt(qty_ret, product) if qty_ret else '',
            'on_hand': self._fmt(on_hand, product),
            'balanced': float_is_zero(diff, precision_rounding=product.uom_id.rounding),
            'diff': self._fmt(diff, product),
        }


class StockLot(models.Model):
    _inherit = 'stock.lot'

    def action_open_traceability_map(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'stock_lot_traceability_map',
            'name': _('Sơ đồ truy xuất: %s', self.name),
            'params': {'lot_id': self.id},
        }

    def _trace_get_lot(self, lot_id):
        lot = self.browse(lot_id).exists()
        if not lot:
            raise UserError(_('Không tìm thấy lô.'))
        lot.check_access_rights('read')
        lot.check_access_rule('read')
        if lot.product_id.tracking == 'none':
            raise UserError(_('Sản phẩm không theo dõi theo lô/sê-ri.'))
        return lot

    @api.model
    def get_traceability_map(self, lot_id, options=None):
        lot = self._trace_get_lot(lot_id)
        # Đã kiểm tra quyền đọc lô; đọc chứng từ liên quan bằng sudo để sơ đồ không vỡ
        # khi người dùng thiếu quyền Mua/Bán. Mở chứng từ vẫn theo quyền người dùng.
        graph = LotTraceGraph(self.env(su=True), options)
        lot = lot.sudo()
        root = graph.lot_node(lot, center=True)
        graph.trace_up(lot, root)
        graph.trace_down(lot, root)
        res = graph.result()
        res['summary'] = graph.summary(lot)
        res['center_id'] = root
        return res

    @api.model
    def get_traceability_expand(self, lot_id, direction, options=None):
        lot = self._trace_get_lot(lot_id).sudo()
        graph = LotTraceGraph(self.env(su=True), options)
        root = graph.lot_node(lot)
        if direction == 'up':
            graph.trace_up(lot, root)
        elif direction == 'down':
            graph.trace_down(lot, root)
        else:
            raise UserError(_('Hướng mở rộng không hợp lệ.'))
        return graph.result()
