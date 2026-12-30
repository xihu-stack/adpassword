"""到期改密：用户记得旧密码时的自助修改入口（公开，与 /reset 同级暴露）。

与忘记密码重置的区别：
- 身份证明 = 旧密码本身（比短信更强，不消耗短信额度）
- 走 AD 标准用户自改（unicodePwd 删旧加新），遵循最短密码期/密码历史策略
- 旧密码已过期（AD 拒绝绑定 data 532/773）时引导去 /reset 短信重置
"""
from datetime import datetime, timedelta

from flask import Blueprint, request, jsonify, render_template, current_app, session

change_bp = Blueprint('change', __name__)

# 失败锁定参数（复用 SmsRateLimit 行计数）。每账号上限刻意低于 AD 默认锁定阈值(5)，
# 防止页面爆破把域账号锁死；IP 维度再兜一层。
CHANGE_FAIL_USER_LIMIT = 3
CHANGE_FAIL_USER_WINDOW = 15   # 分钟
CHANGE_FAIL_IP_LIMIT = 10
CHANGE_FAIL_IP_WINDOW = 30     # 分钟

# DEMO 模式约定口令（页面上有提示，仅演示/测试用）
DEMO_OLD_PASSWORD = 'Old@12345'
DEMO_EXPIRED_PASSWORD = 'Expired@123'


def _fail(message, code=None, status=400):
    payload = {'success': False, 'message': message}
    if code:
        payload['code'] = code  # 前端据 'expired' 展示"去短信重置"引导
    return jsonify(payload), status


def _audit(action, target_user=None, details=None):
    """审计日志，失败不影响主流程。"""
    try:
        from utils.logger import log_operation
        log_operation(action, target_user=target_user, details=details)
    except Exception:
        pass


def _rl(key_type, key_value):
    from models.models import SmsRateLimit
    return SmsRateLimit.query.filter_by(key_type=key_type, key_value=key_value).first()


def _check_fail_lock(key_type, key_value, limit, window_min):
    """是否已因失败过多被锁定。返回 (allowed, message)。"""
    from datetime import datetime, timedelta
    rl = _rl(key_type, key_value)
    if rl and rl.sent_count >= limit:
        elapsed = datetime.now() - rl.window_start
        if elapsed < timedelta(minutes=window_min):
            remaining = int((timedelta(minutes=window_min) - elapsed).total_seconds() / 60) + 1
            return False, f'尝试次数过多，请 {remaining} 分钟后再试'
    return True, None


def _record_fail(key_type, key_value, window_min):
    """记一次失败；窗口过期先清零。"""
    from models.models import db, SmsRateLimit
    now = datetime.now()
    rl = _rl(key_type, key_value)
    if not rl:
        rl = SmsRateLimit(key_type=key_type, key_value=key_value,
                          sent_count=0, window_start=now)
        db.session.add(rl)
    if now - rl.window_start > timedelta(minutes=window_min):
        rl.sent_count = 0
        rl.window_start = now
    rl.sent_count += 1
    db.session.commit()


def _clear_fails(email, ip):
    """成功后清失败计数。"""
    from models.models import db
    for key_type, key_value in (('change_fail_user', email), ('change_fail_ip', ip)):
        rl = _rl(key_type, key_value)
        if rl:
            rl.sent_count = 0
            rl.window_start = datetime.now()
    db.session.commit()


@change_bp.route('/change')
def change_page():
    return render_template('change.html', demo=current_app.config.get('DEMO_MODE'))


@change_bp.route('/change/do-change', methods=['POST'])
def do_change():
    data = request.get_json(silent=True) or {}
    email = data.get('email')
    old_pw = data.get('old_password')
    new_pw = data.get('new_password')
    confirm = data.get('confirm_password')

    # ---- 输入校验（类型/长度兜底，防 500）----
    if not isinstance(email, str) or not email.strip() or len(email) > 254:
        return _fail('请输入正确的域账号邮箱')
    if not isinstance(old_pw, str) or not old_pw:
        return _fail('请输入当前密码')
    if not isinstance(new_pw, str) or not new_pw or not isinstance(confirm, str):
        return _fail('请输入新密码')
    if len(new_pw) > 128:
        return _fail('新密码过长（最多 128 位）')
    if new_pw != confirm:
        return _fail('两次输入的新密码不一致')
    email = email.strip().lower()

    # ---- 失败锁定检查（IP + 账号）----
    ip = request.remote_addr
    ok, msg = _check_fail_lock('change_fail_ip', ip, CHANGE_FAIL_IP_LIMIT, CHANGE_FAIL_IP_WINDOW)
    if not ok:
        return _fail(msg, status=429)
    ok, msg = _check_fail_lock('change_fail_user', email, CHANGE_FAIL_USER_LIMIT, CHANGE_FAIL_USER_WINDOW)
    if not ok:
        return _fail(msg, status=429)

    # ---- 本地密码策略预检（不消耗失败次数）----
    from services.reset_service import validate_password
    ok, msg = validate_password(new_pw, current_app.config)
    if not ok:
        return _fail(msg)
    email_user = email.split('@')[0]
    if len(email_user) >= 3 and email_user in new_pw.lower():
        return _fail('新密码不能包含用户名，请换一个')

    # ---- DEMO 模式（不连真实 AD）----
    if current_app.config.get('DEMO_MODE'):
        if old_pw == DEMO_EXPIRED_PASSWORD:
            _audit('password_change_expired', target_user=email, details='演示：旧密码已过期')
            return _fail('密码已过期，无法用旧密码修改，请使用"忘记密码"短信重置', 'expired')
        if old_pw != DEMO_OLD_PASSWORD:
            _record_fail('change_fail_user', email, CHANGE_FAIL_USER_WINDOW)
            _record_fail('change_fail_ip', ip, CHANGE_FAIL_IP_WINDOW)
            _audit('password_change_old_wrong', target_user=email, details='演示：旧密码错误')
            return _fail('账号或当前密码不正确')
        _clear_fails(email, ip)
        _audit('password_change_ok', target_user=email, details='演示：自助改密成功')
        return jsonify({'success': True, 'message': '密码修改成功（演示模式）'})

    # ---- 查找用户（含 mail→UPN / mobile→办公室电话 回退）----
    from models.models import Domain
    from services.ldap_service import LdapService
    domain = Domain.query.filter_by(is_active=True).order_by(Domain.id).first()
    if not domain:
        return _fail('服务暂不可用，请联系管理员')
    info = LdapService.lookup_user_by_email(domain, email)

    # 未找到/禁用/保护名单 → 与"密码错误"同提示（防枚举），但计失败
    protected_hit = False
    if info:
        from services.reset_service import ResetService
        protected = ResetService()._protected_list()
        candidates = {(info.get('user_dn') or '').lower(),
                      (info.get('sam_account_name') or '').lower()}
        candidates.update(m.lower() for m in info.get('member_of', []))
        protected_hit = any(p in candidates for p in protected)
    if not info or info.get('disabled') or protected_hit:
        _record_fail('change_fail_user', email, CHANGE_FAIL_USER_WINDOW)
        _record_fail('change_fail_ip', ip, CHANGE_FAIL_IP_WINDOW)
        _audit('password_change_failed', target_user=email, details='用户不存在/禁用/保护名单拦截')
        return _fail('账号或当前密码不正确')

    # ---- AD 标准用户自改 ----
    ok, msg, code = LdapService.user_change_password(domain, info['user_dn'], old_pw, new_pw)
    if not ok:
        if code in ('expired', 'must_change'):
            _audit('password_change_expired', target_user=email, details='旧密码已失效，引导重置')
            return _fail(msg, 'expired')
        if code == 'wrong_old':
            _record_fail('change_fail_user', email, CHANGE_FAIL_USER_WINDOW)
            _record_fail('change_fail_ip', ip, CHANGE_FAIL_IP_WINDOW)
            _audit('password_change_old_wrong', target_user=email, details='旧密码验证失败')
            return _fail('账号或当前密码不正确')
        _audit('password_change_failed', target_user=email, details=msg or '改密失败')
        return _fail(msg or '密码修改失败，请联系管理员')

    _clear_fails(email, ip)
    _audit('password_change_ok', target_user=email, details='自助改密成功（旧密码验证）')
    return jsonify({'success': True, 'message': '密码修改成功'})
