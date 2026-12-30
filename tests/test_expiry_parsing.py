"""到期名单的 AD 时间解析：ldap3 对 2.5.5.16(Interval/Int64) 属性会自动转换——
maxPwdAge → timedelta、pwdLastSet → tz-aware datetime。
曾在生产误判：int(timedelta) 抛异常被吞 → 域策略被当成"永不过期"。"""
from datetime import datetime, timedelta, timezone

from services.ldap_service import pwdage_days, pwdlastset_dt


def test_pwdage_days_from_timedelta():
    """ldap3 带 schema 时 maxPwdAge 返回 timedelta（真实生产形态）"""
    assert pwdage_days(timedelta(days=180)) == 180
    assert pwdage_days(timedelta(days=-180)) == 180


def test_pwdage_days_from_raw_ticks():
    """无 schema 时 maxPwdAge 是负 100ns tick 整数（-180 天）"""
    assert pwdage_days(-180 * 86400 * 10**7) == 180


def test_pwdage_days_never_expires():
    """0/缺失/AD 永不过期哨兵值(超大) → None"""
    assert pwdage_days(0) is None
    assert pwdage_days(None) is None
    assert pwdage_days('') is None
    assert pwdage_days(-9223372036854775808) is None   # AD "never" 哨兵
    assert pwdage_days(timedelta(days=10675199)) is None


def test_pwdlastset_dt_from_datetime():
    """ldap3 带 schema 时 pwdLastSet 返回 tz-aware datetime（真实生产形态）"""
    d = datetime(2026, 9, 10, 13, 42, 3, tzinfo=timezone.utc)
    assert pwdlastset_dt(d) == d
    # naive datetime 会被视为 UTC
    assert pwdlastset_dt(d.replace(tzinfo=None)) == d


def test_pwdlastset_dt_from_raw_ticks():
    """无 schema 时 pwdLastSet 是 1601 纪元的 100ns tick"""
    d = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    ticks = int((d - datetime(1601, 1, 1, tzinfo=timezone.utc)).total_seconds() * 10**7)
    assert pwdlastset_dt(ticks) == d


def test_pwdlastset_dt_zero_and_junk():
    """pwdLastSet=0（下次登录强制改密）/垃圾值 → None"""
    assert pwdlastset_dt(0) is None
    assert pwdlastset_dt(None) is None
    assert pwdlastset_dt('abc') is None
    # tick=0 被 schema 转成 1601 日期同样视为强制改密
    assert pwdlastset_dt(datetime(1601, 1, 1, tzinfo=timezone.utc)) is None
