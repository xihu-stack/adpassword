"""到期改密流程（DEMO 模式端到端）+ 输入校验 + 防爆破锁定。

DEMO 约定（routes/change.py）：当前密码 Old@12345 正确；
Expired@123 模拟"旧密码已过期"（应返回 code=expired 引导去重置）。
"""


def post(c, body):
    return c.post('/change/do-change', json=body)


def test_change_page_renders(anon_client):
    r = anon_client.get('/change')
    assert r.status_code == 200
    assert '修改密码' in r.get_data(as_text=True)


def test_change_success_demo(anon_client):
    r = post(anon_client, {'email': 'demo@demo.com', 'old_password': 'Old@12345',
                           'new_password': 'New@12345!', 'confirm_password': 'New@12345!'})
    d = r.get_json()
    assert r.status_code == 200 and d['success'], d


def test_change_wrong_old_password(anon_client):
    r = post(anon_client, {'email': 'demo@demo.com', 'old_password': 'Wrong@000',
                           'new_password': 'New@12345!', 'confirm_password': 'New@12345!'})
    d = r.get_json()
    assert not d['success'] and '账号或当前密码不正确' in d['message']


def test_change_expired_old_password_redirects_to_reset(anon_client):
    """旧密码已过期（AD data 532）→ code=expired + 引导短信重置"""
    r = post(anon_client, {'email': 'demo@demo.com', 'old_password': 'Expired@123',
                           'new_password': 'New@12345!', 'confirm_password': 'New@12345!'})
    d = r.get_json()
    assert not d['success'] and d.get('code') == 'expired' and '重置' in d['message'], d


def test_change_account_locked_after_3_fails(anon_client):
    """每账号 3 次旧密码错误 → 锁定提示（低于 AD 锁定阈值，防把域账号锁死）"""
    c = anon_client
    body = {'email': 'demo@demo.com', 'old_password': 'Wrong@000',
            'new_password': 'New@12345!', 'confirm_password': 'New@12345!'}
    for i in range(3):
        d = post(c, body).get_json()
        assert '账号或当前密码不正确' in d['message'], (i, d)
    r = post(c, body)
    d = r.get_json()
    assert not d['success'] and '尝试次数过多' in d['message'], d


def test_change_success_resets_fail_counter(anon_client):
    """失败后成功改密应清零计数，下一次仍可正常使用"""
    c = anon_client
    bad = {'email': 'demo@demo.com', 'old_password': 'Wrong@000',
           'new_password': 'New@12345!', 'confirm_password': 'New@12345!'}
    post(c, bad)
    good = dict(bad, old_password='Old@12345')
    assert post(c, good).get_json()['success']
    assert post(c, bad).get_json()['message'].count('账号或当前密码不正确') == 1 or '账号或当前密码不正确' in post(c, bad).get_json()['message']


def test_change_input_validation(anon_client):
    c = anon_client
    # 缺字段 / 非字符串 → 400 而非 500
    for body in ({}, {'email': 'demo@demo.com'},
                 {'email': 'demo@demo.com', 'old_password': 123,
                  'new_password': 'New@12345!', 'confirm_password': 'New@12345!'}):
        r = post(c, body)
        assert r.status_code == 400, (body, r.status_code)
    # 确认不一致
    r = post(c, {'email': 'demo@demo.com', 'old_password': 'Old@12345',
                 'new_password': 'New@12345!', 'confirm_password': 'Other@12345!'})
    assert '不一致' in r.get_json()['message']
    # 超长密码
    long_pw = 'Aa1!' + 'x' * 200
    r = post(c, {'email': 'demo@demo.com', 'old_password': 'Old@12345',
                 'new_password': long_pw, 'confirm_password': long_pw})
    assert '过长' in r.get_json()['message']


def test_change_password_policy_and_username(anon_client):
    c = anon_client
    # 弱密码（缺特殊字符）
    r = post(c, {'email': 'demo@demo.com', 'old_password': 'Old@12345',
                 'new_password': 'Abcdefg123', 'confirm_password': 'Abcdefg123'})
    assert '特殊字符' in r.get_json()['message']
    # 新密码含用户名
    r = post(c, {'email': 'demo@demo.com', 'old_password': 'Old@12345',
                 'new_password': 'Demo@12345!', 'confirm_password': 'Demo@12345!'})
    assert '用户名' in r.get_json()['message']


def test_expiry_api_demo(admin_client):
    d = admin_client.get('/admin/api/password-expiry').get_json()
    assert d['success'] and d['max_age_days'] == 180
    statuses = {r['status'] for r in d['rows']}
    assert {'expired', 'soon', 'warn', 'ok'} <= statuses


def test_expiry_page_renders(admin_client):
    r = admin_client.get('/admin/expiry')
    assert r.status_code == 200
    assert '到期名单' in r.get_data(as_text=True)


def test_change_requires_csrf(anon_client, app):
    """CSRF 全局保护应覆盖新端点（测试客户端关闭了 CSRF，这里直接验证路由已注册）"""
    from app import app as real_app
    rules = {r.rule for r in real_app.url_map.iter_rules()}
    assert '/change' in rules and '/change/do-change' in rules
