"""Markdown rendering for the public cost-archive governance lifecycle."""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def money(value: Any) -> str:
    return f"{Decimal(str(value)):,.2f}"


def render_archive_markdown(result: dict[str, Any]) -> str:
    archive = result["archive"]
    v1, v2 = result["v1"], result["v2"]
    alpha_batch = result["alpha_batch"]
    boundary_batch = result["boundary_batch"]
    corrected_batch = result["corrected_boundary_batch"]
    answer = result["title_answer"]

    lines: list[str] = []
    lines.append("# 公开执行成本档：两个账号各一笔费用，谁能入档？")
    lines.append("")
    lines.append("交付路线：**路线 B——允许逐个失效的容器，到场时补查真实授权**（另一条冻结包路线见文末对照）。")
    lines.append("")
    lines.append("## 1. 标题问题的答案")
    lines.append("")
    lines.append(f"- **{answer['conclusion']}**")
    lines.append("")
    lines.append("| 账号 | 标本 | v1 状态 | v2 状态 | 判定原因 |")
    lines.append("|---|---|---|---|---|")
    lines.append(
        f"| P-TEACH-ALPHA | {answer['alpha']['specimen_id']} | "
        f"{'入档' if answer['alpha']['in_v1'] else '未入档'} | "
        f"{'保留入档' if answer['alpha']['in_v2'] else '未入档'} | {answer['alpha']['reason']} |"
    )
    lines.append(
        f"| P-BOUNDARY-JITTER | {answer['boundary']['v1_specimen']} → "
        f"{answer['boundary']['v2_specimen']} | "
        f"{answer['boundary']['v1_state']} | {answer['boundary']['v2_state']} | "
        f"{answer['boundary']['reason']} |"
    )
    lines.append("")

    lines.append("## 2. 真实执行成本分解（只认本轮快照里的教学报价）")
    lines.append("")
    lines.append("每条交易腿都锚定成交当拍的只追加快照：卖出用当时 bid、买入用当时 ask；")
    lines.append("短差 = 可成交价与同一快照参考价之差，费用按成交名义额与费率独立重算核对。")
    lines.append("不读取成交公告之后才能看见的价格。")
    lines.append("")
    lines.append(_batch_table("Alpha 真实成本批（两腿，一笔费用批次）", alpha_batch))
    lines.append("")
    lines.append(_batch_table("Boundary 真实成本批（一腿，一笔费用批次）", boundary_batch))
    lines.append("")
    lines.append(
        f"Boundary 费用更正：旧费 {money(boundary_batch.fees_total)} → "
        f"交付方按自己掌握的 0.0003 费率、用本轮 ask=97.04 与整手参数重算得 "
        f"{money(corrected_batch.fees_total)}（短差不变 "
        f"{money(corrected_batch.shortfall_total)}）；内容哈希随之改变，旧标本不回写。"
    )
    lines.append("")

    lines.append("## 3. 资金补入为什么不是费用")
    lines.append("")
    lines.append("资金流分离区间里的两笔外部投入被成本档明确拒收并写入链式审计：")
    lines.append("")
    lines.append("| 事件 | 金额（CNY） | 处理 |")
    lines.append("|---|---:|---|")
    lines.append("| EXTERNAL_CASH 新预算 | 80,000.00 | 外部现金流入，拒绝作为成本标本 |")
    lines.append("| EXTERNAL_POSITION 追加 1,000 份票券 | 99,000.00 | 外部实物投入（99.00×1,000），拒绝作为成本标本 |")
    lines.append("")
    lines.append(
        "规则：只有真实成交产生的费与买卖价差短差进入执行成本；外部现金/实物补入是资本流入，"
        "通过 `build_performance_bridge` 与价格涨跌 P&L 分列，绝不计入费用。"
    )
    lines.append("")

    lines.append("## 4. 材料不足时的挂起（不静默丢弃）")
    lines.append("")
    lines.append(
        f"Boundary 首件 `{answer['boundary']['v1_specimen']}` 注册时 consent=CONDITIONAL 且 "
        "line_public=False，容器逐项判定为 **PENDING**，v1 时点显式保留的原因是："
        f"`{answer['boundary']['v1_pending_reason']}`。v1 清单在 `excluded` 中列出它，"
        "而不是把它悄悄塞进聚合；之后隔壁教研台撤出有条件贡献，该件转为 "
        f"**{answer['boundary']['later_state']}**，撤出原因也留在链式审计里。"
    )
    lines.append("")

    lines.append("## 5. 正式交付的版本保证")
    lines.append("")
    lines.append("| 版本 | 固化时间 | 入档标本 | 清单 SHA-256 | 前版哈希 |")
    lines.append("|---|---|---|---|---|")
    for manifest in (v1, v2):
        lines.append(
            f"| {manifest.version} | {manifest.created_at} | "
            f"{', '.join(manifest.included_specimen_ids) or '（无）'} | "
            f"`{manifest.manifest_sha256[:16]}…` | "
            f"{('`' + manifest.predecessor_manifest_sha256[:16] + '…`') if manifest.predecessor_manifest_sha256 else '无'} |"
        )
    lines.append("")
    lines.append(v1.delivery_guarantee)
    lines.append("")

    lines.append("### 5.1 已保留总计")
    lines.append("")
    for manifest in (v1, v2):
        totals = manifest.retained_totals["published_version_totals"]
        retained = manifest.retained_totals["retained_from_prior_versions"]
        if retained:
            prior_totals = retained["totals"]
            retained_text = (
                f"保留 {retained['version']} 总计（gross {money(prior_totals['gross_notional'])}、"
                f"费 {money(prior_totals['fees_total'])}、短差 {money(prior_totals['shortfall_total'])}、"
                f"成本 {money(prior_totals['total_execution_cost'])}）"
            )
        else:
            retained_text = "无历史版本"
        lines.append(
            f"- **{manifest.version}**：gross {money(totals['gross_notional'])}、"
            f"费 {money(totals['fees_total'])}、短差 {money(totals['shortfall_total'])}、"
            f"执行成本合计 {money(totals['total_execution_cost'])}；{retained_text}。"
        )
    lines.append("")

    lines.append("### 5.2 改版范围（v2 相对 v1）")
    lines.append("")
    scope = v2.change_scope
    lines.append(f"- 新增：{', '.join(scope['added'])}；失效：{', '.join(scope['invalidated'])}")
    correction = scope["fee_correction"]
    lines.append(
        f"- 费用更正：{correction['specimen']} 旧费 {money(correction['old_fee'])} → "
        f"纠正费 {money(correction['corrected_fee'])}；旧哈希 "
        f"`{correction['old_content_sha256'][:16]}…`，新哈希 "
        f"`{correction['new_content_sha256'][:16]}…`。"
    )
    lines.append(
        f"- 撤权：{scope['grant_scope_revoked']['grant']} 撤掉对 "
        f"{scope['grant_scope_revoked']['specimen']} 的一份授权使用范围"
        f"（先由 {scope['grant_scope_transferred']['from']} 接续到 "
        f"{scope['grant_scope_transferred']['to']}）；"
        f"资源窗 {scope['window_closed']} 关闭，独立审阅者只剩一个资源窗。"
    )
    lines.append("")

    lines.append("### 5.3 获准对照账的发放情况")
    lines.append("")
    lines.append("| 授权 | 受托人 | 资源窗 | 窗是否开 | 授权状态 | 生效范围（与当前入档标本交集） |")
    lines.append("|---|---|---|---|---|---|")
    for grant in v2.grants_effective:
        lines.append(
            f"| {grant['grant_id']} | {grant['trustee_id']} | {grant['resource_window_id']} | "
            f"{'开' if grant['window_open'] else '关'} | {grant['grant_state']} | "
            f"{', '.join(grant['effective_scopes']) or '（无生效范围）'} |"
        )
    lines.append("")
    lines.append(
        "受托人 A 的 Boundary 范围已被撤，其 Alpha 范围仍在唯一开着的资源窗内生效；"
        "受托人 B 的窗口已关闭，授权不再生效。每一次撤权只影响被点名的那一份使用范围。"
    )
    lines.append("")

    lines.append("### 5.4 非实名合成样本桶")
    lines.append("")
    lines.append("合成样本只能由可贡献且线路公开的标本捐赠，工具与组合均用哈希化名：")
    lines.append("")
    lines.append("| 样本 | 来源标本 | 组合化名 | 捐赠时间 |")
    lines.append("|---|---|---|---|")
    for sample in archive.synthetic_samples.values():
        lines.append(
            f"| {sample.sample_id} | {sample.derived_from_specimen} | "
            f"{sample.portfolio_pseudonym} | {sample.donated_at} |"
        )
    lines.append("")

    lines.append("## 6. 路线选择说明")
    lines.append("")
    lines.append(
        "题目允许二选一：(A) 发布稳住原承诺聚合范围的冻结包再补变更说明；"
        "(B) 用允许逐个失效的容器在到场时补查真实授权。本交付选择 **B**，因为本题存在"
        "条件贡献撤出、旧轮费用更正和单份授权撤权三类逐项变化——容器能让失效、挂起与"
        "恢复都保持逐项可审计，且每个正式版本仍以冻结清单哈希给出与路线 A 同等的版本保证。"
    )
    lines.append("")
    if "frozen_v1" in result:
        lines.append("路线 A 也已作为对照实现（`frozen_package_v1.json` / `frozen_package_v2.json`）：")
        lines.append("")
        lines.append("| 冻结包 | 固化自版本 | 聚合范围 | 包哈希 |")
        lines.append("|---|---|---|---|")
        for package in (result["frozen_v1"], result["frozen_v2"]):
            lines.append(
                f"| {package.package_id} | {package.frozen_from_version} | "
                f"{', '.join(package.aggregation_scope)} | `{package.package_sha256[:16]}…` |"
            )
        lines.append("")
        lines.append(
            "两条路线都满足“正式交付即固化、变化只产生新产物”：冻结包对范围内每个标本"
            "记录内容哈希，任一标本事后被改动都会在校验时暴露；容器路线则进一步允许逐项失效。"
        )
        lines.append("")
    lines.append(
        f"链式审计完整：{'是' if archive.verify_audit_chain() else '否'}；"
        f"审计条目 {len(archive.audit_log)} 条，逐条含前条哈希。"
    )
    lines.append("")
    return "\n".join(lines)


def _batch_table(title: str, batch: Any) -> str:
    rows = [f"**{title}**（账号 {batch.portfolio_id}，场次 {batch.session_id}）", ""]
    rows.append(
        "| 成交腿 | 时间 | 数据时点 | 方向/工具 | 手×份 | bid/ask | 参考价 | 成交价 | 名义额 | 费 | 单位短差 | 短差合计 | 腿成本 |"
    )
    rows.append("|---|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|")
    for leg in batch.legs:
        rows.append(
            f"| {leg.leg_id} | {leg.timestamp[11:16]} | {leg.data_as_of[11:16]} | "
            f"{leg.side} {leg.instrument_id} | {leg.lots}×{leg.units} | "
            f"{money(leg.quote_bid)}/{money(leg.quote_ask)} | {money(leg.ref_price)} | "
            f"{money(leg.execution_price)} | {money(leg.gross)} | {money(leg.fee)} | "
            f"{money(leg.shortfall_per_unit)} | {money(leg.shortfall_total)} | "
            f"{money(leg.total_cost)} |"
        )
    rows.append(
        f"| **批次合计** |  |  | {batch.leg_count} 腿 |  |  |  |  | "
        f"**{money(batch.gross_notional)}** | **{money(batch.fees_total)}** |  | "
        f"**{money(batch.shortfall_total)}** | **{money(batch.total_execution_cost)}** |"
    )
    return "\n".join(rows)
