{
    'name': 'Sơ đồ truy xuất lô',
    'version': '17.0.1.3.0',
    'category': 'Inventory/Inventory',
    'summary': 'Theo dõi lô dạng workflow: từ đâu vào, chuyển nội bộ, ra đâu, sản xuất thành gì',
    'author': 'Wokwy (quochuy.software@gmail.com)',
    'depends': ['stock', 'mrp'],
    'data': [
        'views/stock_lot_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'stock_lot_traceability_map/static/src/traceability_map/*',
        ],
    },
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
}
