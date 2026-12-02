// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useState,
} from 'react';
import Alert from 'antd/lib/alert';
import Button from 'antd/lib/button';
import Card from 'antd/lib/card';
import Col from 'antd/lib/col';
import Empty from 'antd/lib/empty';
import Progress from 'antd/lib/progress';
import Radio from 'antd/lib/radio';
import Row from 'antd/lib/row';
import Select from 'antd/lib/select';
import Space from 'antd/lib/space';
import Spin from 'antd/lib/spin';
import Table, { ColumnsType } from 'antd/lib/table';
import Tag from 'antd/lib/tag';
import Tooltip from 'antd/lib/tooltip';
import Typography from 'antd/lib/typography';
import message from 'antd/lib/message';
import {
    DownloadOutlined,
    LineChartOutlined,
    ReloadOutlined,
} from '@ant-design/icons';

import {
    buildGrafanaEventsUrl,
    exportEventsCsv,
    fetchQcActivity,
    formatWorkingTime,
    humanizeQcEventType,
    QcActivityPayload,
    QcActivityTaskRow,
    QcActivityUserRow,
} from './utils/qc-activity-client';
import {
    fetchTeamQualityInsights,
    TeamQualityInsights,
} from './utils/precedents-client';

const { Text } = Typography;

const ROLE_LABELS: Record<string, { label: string; color: string }> = {
    annotator: { label: 'Annotator', color: 'blue' },
    l1_qc: { label: 'QC Lv1', color: 'geekblue' },
    l2_qc: { label: 'QC Lv2', color: 'purple' },
    dept_head: { label: 'PM', color: 'gold' },
};

interface Props {
    tasks: { task_id: number; task_name: string }[];
    initialTaskId?: number;
}

function Kpi(props: { label: string; value: React.ReactNode; hint: string }): JSX.Element {
    const { label, value, hint } = props;
    return (
        <Card size='small' bordered style={{ borderRadius: 8 }}>
            <Text type='secondary' style={{ fontSize: 12 }}>{label}</Text>
            <div style={{ fontSize: 24, fontWeight: 700, margin: '4px 0' }}>{value}</div>
            <Text type='secondary' style={{ fontSize: 11 }}>{hint}</Text>
        </Card>
    );
}

export default function QcActivityAnalyticsPanel(props: Props): JSX.Element {
    const { tasks, initialTaskId } = props;
    const [days, setDays] = useState<number>(7);
    const [taskId, setTaskId] = useState<number | undefined>(initialTaskId);
    const [data, setData] = useState<QcActivityPayload | null>(null);
    const [loading, setLoading] = useState(false);
    const [exporting, setExporting] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [fallbackInsights, setFallbackInsights] = useState<TeamQualityInsights | null>(null);

    const load = useCallback(async () => {
        setLoading(true);
        setError(null);
        try {
            const payload = await fetchQcActivity({ days, taskId });
            setData(payload);
            if (!payload.insights) {
                try {
                    setFallbackInsights(await fetchTeamQualityInsights({ taskId }));
                } catch (_err) {
                    setFallbackInsights(null);
                }
            } else {
                setFallbackInsights(null);
            }
        } catch (err: any) {
            setData(null);
            setError(err?.response?.data?.detail || err?.message || 'Không thể tải phân tích hoạt động QC');
        } finally {
            setLoading(false);
        }
    }, [days, taskId]);

    useEffect(() => {
        void load();
    }, [load]);

    const onExport = useCallback(async () => {
        setExporting(true);
        try {
            const url = await exportEventsCsv({ days, taskId });
            const link = document.createElement('a');
            link.href = url;
            link.download = '';
            document.body.appendChild(link);
            link.click();
            link.remove();
        } catch (err: any) {
            message.error(err?.response?.data?.detail || err?.message || 'Xuất CSV sự kiện thất bại');
        } finally {
            setExporting(false);
        }
    }, [days, taskId]);

    const taskNames = useMemo(
        () => new Map(tasks.map((t) => [t.task_id, t.task_name])),
        [tasks],
    );

    const userColumns: ColumnsType<QcActivityUserRow> = [
        {
            title: 'Nhân sự',
            dataIndex: 'username',
            render: (_: unknown, row) => row.username || `Người dùng #${row.user_id}`,
        },
        {
            title: 'Vai trò QC',
            dataIndex: 'qc_role',
            render: (role: string | null) => {
                const meta = role ? ROLE_LABELS[role] : null;
                return meta ? <Tag color={meta.color}>{meta.label}</Tag> : <Text type='secondary'>-</Text>;
            },
        },
        {
            title: 'Thời gian làm việc',
            dataIndex: 'working_time_ms',
            align: 'right',
            sorter: (a, b) => a.working_time_ms - b.working_time_ms,
            render: (ms: number) => formatWorkingTime(ms),
        },
        {
            title: 'Sự kiện QC',
            dataIndex: 'qc_events',
            align: 'right',
            sorter: (a, b) => a.qc_events - b.qc_events,
        },
        {
            title: 'Lỗi đã gắn cờ',
            dataIndex: 'issues_raised',
            align: 'right',
            sorter: (a, b) => a.issues_raised - b.issues_raised,
        },
        {
            title: 'Hoạt động gần nhất',
            dataIndex: 'last_activity',
            render: (iso: string | null) => (iso ? new Date(iso).toLocaleString('vi-VN') : '-'),
        },
    ];

    const taskColumns: ColumnsType<QcActivityTaskRow> = [
        {
            title: 'Task',
            dataIndex: 'task_id',
            render: (id: number) => `#${id} ${taskNames.get(id) || ''}`.trim(),
        },
        {
            title: 'Thời gian làm việc',
            dataIndex: 'working_time_ms',
            align: 'right',
            sorter: (a, b) => a.working_time_ms - b.working_time_ms,
            render: (ms: number) => formatWorkingTime(ms),
        },
        { title: 'Sự kiện QC', dataIndex: 'qc_events', align: 'right' },
        { title: 'Lượt nộp QC', dataIndex: 'submissions', align: 'right' },
        { title: 'Lượt trả sửa lại', dataIndex: 'rework_returns', align: 'right' },
        { title: 'Nhân sự hoạt động', dataIndex: 'active_users', align: 'right' },
    ];

    const totals = data?.totals;
    const insights = data?.insights || fallbackInsights;
    const maxTypeCount = Math.max(1, ...(data?.qc_events_by_type || []).map((r) => r.count));
    const maxCodeCount = Math.max(1, ...(data?.defect_codes || []).map((r) => r.count));
    const maxDayQc = Math.max(1, ...(data?.timeline || []).map((r) => r.qc_events));
    const maxDayTime = Math.max(1, ...(data?.timeline || []).map((r) => r.working_time_ms));
    const grafanaUrl = buildGrafanaEventsUrl(
        data?.grafana?.all_events_url || '/analytics/d/EIGSTDAVz/all-events',
        { days, taskId },
    );

    return (
        <div className='cvat-ext-qc-activity-panel'>
            <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10, marginBottom: 16 }}>
                <Space size={10} wrap>
                    <Radio.Group value={days} onChange={(e) => setDays(e.target.value)} buttonStyle='solid'>
                        <Radio.Button value={1}>24 giờ</Radio.Button>
                        <Radio.Button value={7}>7 ngày</Radio.Button>
                        <Radio.Button value={30}>30 ngày</Radio.Button>
                        <Radio.Button value={90}>90 ngày</Radio.Button>
                    </Radio.Group>
                    <Select
                        allowClear
                        showSearch
                        optionFilterProp='label'
                        placeholder='Tất cả Task 3D'
                        style={{ minWidth: 240 }}
                        value={taskId}
                        onChange={(val) => setTaskId(typeof val === 'number' ? val : undefined)}
                        options={tasks.map((t) => ({ value: t.task_id, label: `#${t.task_id} ${t.task_name}` }))}
                    />
                </Space>
                <Space size={8} wrap>
                    <Button icon={<ReloadOutlined spin={loading} />} onClick={load}>Làm mới</Button>
                    <Tooltip title='Tải tệp CSV sự kiện thô theo khung thời gian và Task đang chọn'>
                        <Button icon={<DownloadOutlined />} loading={exporting} onClick={onExport}>
                            Xuất CSV sự kiện
                        </Button>
                    </Tooltip>
                    <Tooltip title='Mở bảng điều khiển Grafana theo cùng khung thời gian và Task'>
                        <Button icon={<LineChartOutlined />} href={grafanaUrl} target='_blank' rel='noreferrer'>
                            Mở trên Grafana
                        </Button>
                    </Tooltip>
                </Space>
            </div>

            {error ? <Alert type='error' showIcon message={error} style={{ marginBottom: 16 }} /> : null}
            {data && !data.available ? (
                <Alert
                    type='warning'
                    showIcon
                    message={`Kho lưu trữ phân tích hiện chưa kết nối được (${data.reason || 'chưa rõ nguyên nhân'}).`}
                    style={{ marginBottom: 16 }}
                />
            ) : null}

            {loading && !data ? (
                <div style={{ textAlign: 'center', padding: '60px 0' }}>
                    <Spin size='large' />
                </div>
            ) : null}

            {data ? (
                <>
                    <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
                        <Col xs={24} sm={12} lg={4}>
                            <Kpi label='Thời gian làm việc' value={formatWorkingTime(totals?.working_time_ms)} hint='Ghi nhận trong giao diện gán nhãn & duyệt' />
                        </Col>
                        <Col xs={24} sm={12} lg={4}>
                            <Kpi label='Nhân sự hoạt động' value={totals?.active_users ?? 0} hint='Có ít nhất một sự kiện được ghi nhận' />
                        </Col>
                        <Col xs={24} sm={12} lg={4}>
                            <Kpi label='Sự kiện QC' value={totals?.qc_events ?? 0} hint='Gắn cờ lỗi, phán quyết, chuyển bước' />
                        </Col>
                        <Col xs={24} sm={12} lg={4}>
                            <Kpi label='Lượt nộp QC' value={totals?.submissions ?? 0} hint='Số lượt gửi Job lên QC' />
                        </Col>
                        <Col xs={24} sm={12} lg={4}>
                            <Kpi label='Lượt trả sửa lại' value={totals?.rework_returns ?? 0} hint='Số lượt trả Job về Annotator' />
                        </Col>
                        <Col xs={24} sm={12} lg={4}>
                            <Kpi label='Sự kiện khác' value={totals?.stock_events ?? 0} hint='Sự kiện CVAT chuẩn từ trình duyệt & máy chủ' />
                        </Col>
                    </Row>

                    <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
                        <Col xs={24} lg={8}>
                            <Card size='small' title='Sự kiện QC theo loại'>
                                {data.qc_events_by_type.length === 0 ? (
                                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description='Không có sự kiện QC trong khoảng thời gian này' />
                                ) : data.qc_events_by_type.map((row) => (
                                    <div key={row.event_type} style={{ marginBottom: 6 }}>
                                        <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                                            <Text style={{ fontSize: 12 }}>{humanizeQcEventType(row.event_type)}</Text>
                                            <Text strong style={{ fontSize: 12 }}>{row.count}</Text>
                                        </div>
                                        <Progress percent={Math.round((row.count / maxTypeCount) * 100)} showInfo={false} size='small' />
                                    </div>
                                ))}
                            </Card>
                        </Col>
                        <Col xs={24} lg={8}>
                            <Card size='small' title='Mã lỗi xuất hiện nhiều nhất'>
                                {data.defect_codes.length === 0 ? (
                                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description='Không có sự kiện gắn mã lỗi trong khoảng thời gian này' />
                                ) : data.defect_codes.map((row) => (
                                    <div key={row.code} style={{ marginBottom: 6 }}>
                                        <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                                            <Text code style={{ fontSize: 12 }}>{row.code}</Text>
                                            <Text strong style={{ fontSize: 12 }}>{row.count}</Text>
                                        </div>
                                        <Progress
                                            percent={Math.round((row.count / maxCodeCount) * 100)}
                                            showInfo={false}
                                            size='small'
                                            strokeColor='#fa8c16'
                                        />
                                    </div>
                                ))}
                            </Card>
                        </Col>
                        <Col xs={24} lg={8}>
                            <Card size='small' title='Hoạt động theo ngày'>
                                {data.timeline.length === 0 ? (
                                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description='Không có hoạt động trong khoảng thời gian này' />
                                ) : (
                                    <div style={{ maxHeight: 320, overflowY: 'auto' }}>
                                        {data.timeline.slice().reverse().map((row) => (
                                            <div key={row.date} style={{ marginBottom: 8 }}>
                                                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                                                    <Text style={{ fontSize: 12 }}>{row.date}</Text>
                                                    <Text type='secondary' style={{ fontSize: 12 }}>
                                                        {`${formatWorkingTime(row.working_time_ms)} làm việc, ${row.qc_events} sự kiện QC`}
                                                    </Text>
                                                </div>
                                                <Progress
                                                    percent={Math.round((row.working_time_ms / maxDayTime) * 100)}
                                                    showInfo={false}
                                                    size='small'
                                                />
                                                <Progress
                                                    percent={Math.round((row.qc_events / maxDayQc) * 100)}
                                                    showInfo={false}
                                                    size='small'
                                                    strokeColor='#722ed1'
                                                />
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </Card>
                        </Col>
                    </Row>

                    <Card size='small' title='Hoạt động theo nhân sự' style={{ marginBottom: 16 }}>
                        <Table<QcActivityUserRow>
                            size='small'
                            rowKey='user_id'
                            columns={userColumns}
                            dataSource={data.users}
                            pagination={{ pageSize: 10, hideOnSinglePage: true }}
                            locale={{ emptyText: 'Chưa có dữ liệu hoạt động nhân sự.' }}
                        />
                    </Card>

                    {typeof taskId === 'number' ? null : (
                        <Card size='small' title='Hoạt động theo Task' style={{ marginBottom: 16 }}>
                            <Table<QcActivityTaskRow>
                                size='small'
                                rowKey='task_id'
                                columns={taskColumns}
                                dataSource={data.tasks}
                                pagination={{ pageSize: 10, hideOnSinglePage: true }}
                                locale={{ emptyText: 'Chưa có dữ liệu hoạt động theo Task.' }}
                            />
                        </Card>
                    )}

                    {insights ? (
                        <Card size='small' title='Đối chiếu 3 mốc, Tiền lệ & Độ nhất quán QC' style={{ marginTop: 16 }}>
                            <Row gutter={[16, 12]}>
                                <Col xs={24} lg={8}>
                                    <Text strong style={{ fontSize: 12 }}>Đối chiếu 3 mốc (S0 → S1 → S2)</Text>
                                    <div style={{ marginTop: 6, display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                                        <Tag>{`Giữ nguyên: ${insights.three_way_diff.counts.unchanged}`}</Tag>
                                        <Tag color='green'>{`Làm tốt: ${insights.three_way_diff.counts.good_work}`}</Tag>
                                        <Tag color='orange'>{`Bỏ sót lỗi: ${insights.three_way_diff.counts.missed_error}`}</Tag>
                                        <Tag color='red'>{`Sửa làm hỏng: ${insights.three_way_diff.counts.made_worse_reverted}`}</Tag>
                                        <Tag color='purple'>{`Bất đồng: ${insights.three_way_diff.counts.disagreement}`}</Tag>
                                    </div>
                                    <div style={{ marginTop: 6, fontSize: 12, color: '#595959' }}>
                                        {`Số Job đối chiếu: ${insights.three_way_diff.jobs_evaluated ?? 0} · Lệch QC: ${(insights.three_way_diff.qc_diff_rate * 100).toFixed(1)}% · Bỏ sót: ${(insights.three_way_diff.missed_error_rate * 100).toFixed(1)}%`}
                                    </div>
                                    {Object.keys(insights.three_way_diff.by_axis || {}).length > 0 ? (
                                        <div style={{ marginTop: 6, display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                                            {Object.entries(insights.three_way_diff.by_axis).map(([ax, st]) => (
                                                <Tag key={ax} style={{ fontSize: 11 }}>{`${ax}: ${st.qc_diff_total}`}</Tag>
                                            ))}
                                        </div>
                                    ) : null}
                                </Col>

                                <Col xs={24} lg={8}>
                                    <Text strong style={{ fontSize: 12 }}>Thư viện tiền lệ &amp; So sánh mở lại</Text>
                                    <div style={{ marginTop: 6, fontSize: 12 }}>
                                        <div>{`Tiền lệ hiệu lực: ${insights.precedent_metrics.total_precedents} · Chuyển cấp chưa khớp: ${insights.precedent_metrics.unmatched_escalated_count}`}</div>
                                        <div>
                                            {`Mở lại (có trích dẫn): ${insights.precedent_metrics.cited_reopen_rate !== null ? `${(insights.precedent_metrics.cited_reopen_rate * 100).toFixed(1)}%` : '—'} (${insights.precedent_metrics.cited_issues_count} lỗi) so với Không trích dẫn: ${insights.precedent_metrics.uncited_reopen_rate !== null ? `${(insights.precedent_metrics.uncited_reopen_rate * 100).toFixed(1)}%` : '—'} (${insights.precedent_metrics.uncited_issues_count} lỗi)`}
                                        </div>
                                        {insights.precedent_metrics.conflicts_count > 0 ? (
                                            <div style={{ color: '#cf1322', marginTop: 4 }}>
                                                {`Phát hiện ${insights.precedent_metrics.conflicts_count} nhóm tiền lệ xung đột`}
                                            </div>
                                        ) : null}
                                        {insights.precedent_metrics.top_cited.length > 0 ? (
                                            <div style={{ marginTop: 6, display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                                                {insights.precedent_metrics.top_cited.slice(0, 5).map((p) => (
                                                    <Tag key={p.id} color='geekblue'>{`${p.code} (${p.citation_count})`}</Tag>
                                                ))}
                                            </div>
                                        ) : null}
                                    </div>
                                </Col>

                                <Col xs={24} lg={8}>
                                    <Text strong style={{ fontSize: 12 }}>Độ nhất quán liên QC</Text>
                                    <div style={{ marginTop: 6, fontSize: 12 }}>
                                        <div>
                                            {`Đồng thuận phán quyết ngang cấp: ${insights.reviewer_consistency.ruling_agreement_rate !== null ? `${(insights.reviewer_consistency.ruling_agreement_rate * 100).toFixed(1)}%` : '—'} (${insights.reviewer_consistency.agreeing_ruling_groups}/${insights.reviewer_consistency.shared_ruling_groups} nhóm chung)`}
                                        </div>
                                        <div>
                                            {`Tỷ lệ lọt lưới L1→L2 TB (S2→S3): ${insights.reviewer_consistency.l1_vs_l2_mean_escape_rate !== null ? `${(insights.reviewer_consistency.l1_vs_l2_mean_escape_rate * 100).toFixed(1)}%` : '—'} (${insights.reviewer_consistency.l1_vs_l2_jobs} Job)`}
                                        </div>
                                        {insights.reviewer_consistency.disagreeing_groups.slice(0, 3).map((ex) => (
                                            <div key={ex.group} style={{ fontSize: 11, color: '#722ed1', marginTop: 3 }}>
                                                {`${ex.group} (${ex.calls} lượt): ${ex.distinct_rulings.join(', ')}`}
                                            </div>
                                        ))}
                                    </div>
                                </Col>
                            </Row>
                        </Card>
                    ) : null}
                </>
            ) : null}
        </div>
    );
}
