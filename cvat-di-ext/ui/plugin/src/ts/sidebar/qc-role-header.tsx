// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React from 'react';
import {
    ApartmentOutlined,
    BookOutlined,
    DownOutlined,
    EyeInvisibleOutlined,
    EyeOutlined,
    LeftOutlined,
    PlayCircleOutlined,
    RightOutlined,
    SettingOutlined,
    TeamOutlined,
    ToolOutlined,
    WarningOutlined,
} from '@ant-design/icons';
import Button from 'antd/lib/button';
import Dropdown from 'antd/lib/dropdown';
import type { MenuProps } from 'antd/lib/menu';
import Radio from 'antd/lib/radio';
import Tag from 'antd/lib/tag';
import Text from 'antd/lib/typography/Text';
import CVATTooltip from 'components/common/cvat-tooltip';

import { QcRoundPolicy } from '../utils/issue-taxonomy';
import {
    getRoleBadgeMeta,
    getWorkStateColor,
    getWorkStateLabel,
    QcRole,
} from './qc-types';

export type RejectionNoteValue = string | {
    note: string;
    author?: string;
    timestamp?: string;
    from_step?: string;
} | null;

export interface QcRoleHeaderProps {
    userRole: QcRole | null;
    pipelineStep: string;
    workState: string;
    l2Required?: boolean;
    reviewRound: number;
    rejectionNote: RejectionNoteValue;
    canStartWork: boolean;
    workflowBusy: boolean;
    canConfigureThresholds: boolean;
    canManageRoster: boolean;
    showNavigationControls: boolean;
    viewMode: 'frame' | 'all';
    onChangeViewMode: (mode: 'frame' | 'all') => void;
    visibleFrameCount: number;
    visibleAllCount: number;
    nearestLeft: number | undefined;
    nearestRight: number | undefined;
    onJumpFrame: (frame: number) => void;
    issuesHidden: boolean;
    onToggleIssuesHidden: (hidden: boolean) => void;
    issuesResolvedHidden: boolean;
    onToggleResolvedHidden: (hidden: boolean) => void;
    onStartWork: () => void;
    onOpenThresholds: () => void;
    onOpenRoster: () => void;
    onOpenOutcomes?: () => void;
    onOpenAutomationDrawer?: () => void;
    onOpenFrequency?: () => void;
    onOpenCatalog?: () => void;
    roundPolicy?: QcRoundPolicy;
}

export default function QcRoleHeader(props: QcRoleHeaderProps): JSX.Element {
    const {
        userRole,
        workState,
        reviewRound,
        rejectionNote,
        canStartWork,
        workflowBusy,
        canConfigureThresholds,
        canManageRoster,
        showNavigationControls,
        viewMode,
        onChangeViewMode,
        visibleFrameCount,
        visibleAllCount,
        nearestLeft,
        nearestRight,
        onJumpFrame,
        issuesHidden,
        onToggleIssuesHidden,
        issuesResolvedHidden,
        onToggleResolvedHidden,
        onStartWork,
        onOpenThresholds,
        onOpenRoster,
        onOpenOutcomes,
        onOpenAutomationDrawer,
        onOpenFrequency,
        onOpenCatalog,
    } = props;

    const roleMeta = getRoleBadgeMeta(userRole);

    const moreMenuItems: MenuProps['items'] = [
        {
            key: 'toggle-closed',
            label: issuesResolvedHidden ? 'Hiện đã đóng' : 'Ẩn đã đóng',
            onClick: () => onToggleResolvedHidden(!issuesResolvedHidden),
        },
        ...(onOpenOutcomes ? [{
            key: 'outcomes',
            icon: <ApartmentOutlined />,
            label: 'Kết quả QC',
            onClick: onOpenOutcomes,
        }] : []),
        ...(onOpenCatalog ? [{
            key: 'catalog',
            icon: <BookOutlined />,
            label: 'Tiền lệ',
            onClick: onOpenCatalog,
        }] : []),
        ...(onOpenFrequency ? [{
            key: 'frequency',
            icon: <BookOutlined />,
            label: 'Tần suất lỗi',
            onClick: onOpenFrequency,
        }] : []),
        ...(onOpenAutomationDrawer ? [{
            key: 'automation',
            icon: <ToolOutlined />,
            label: 'Công cụ tự động',
            onClick: onOpenAutomationDrawer,
        }] : []),
        ...(canManageRoster || canConfigureThresholds ? [{ type: 'divider' as const }] : []),
        ...(canManageRoster ? [{
            key: 'roster',
            icon: <TeamOutlined />,
            label: 'Phân công',
            onClick: onOpenRoster,
        }] : []),
        ...(canConfigureThresholds ? [{
            key: 'thresholds',
            icon: <SettingOutlined />,
            label: 'Ngưỡng lấy mẫu',
            onClick: onOpenThresholds,
        }] : []),
    ];

    return (
        <>
            <div className='cvat-qc-console-header'>
                <div className='cvat-qc-header-row1'>
                    <div className='cvat-qc-role-header-pills'>
                        <Tag color={roleMeta.color} title={roleMeta.badgeText} style={{ margin: 0, fontWeight: 600 }}>
                            {roleMeta.shortLabel}
                        </Tag>
                        {reviewRound > 1 && (
                            <span className='cvat-qc-cap-pill'>{`R${reviewRound}`}</span>
                        )}
                        {workState === 'rejected' && (
                            <Tag color={getWorkStateColor(workState)} style={{ margin: 0 }}>
                                {getWorkStateLabel(workState)}
                            </Tag>
                        )}
                    </div>

                    <div className='cvat-qc-header-actions'>
                        {canStartWork && (
                            <Button
                                size='small'
                                type='primary'
                                icon={<PlayCircleOutlined />}
                                loading={workflowBusy}
                                onClick={onStartWork}
                            >
                                Bắt đầu
                            </Button>
                        )}
                        <CVATTooltip title={issuesHidden ? 'Hiện lỗi 3D' : 'Ẩn lỗi 3D'}>
                            <Button
                                size='small'
                                type='text'
                                icon={issuesHidden ? <EyeInvisibleOutlined /> : <EyeOutlined />}
                                onClick={() => onToggleIssuesHidden(!issuesHidden)}
                            />
                        </CVATTooltip>
                        {userRole !== 'annotator' && (
                            <Dropdown menu={{ items: moreMenuItems }} trigger={['click']} placement='bottomRight'>
                                <Button size='small' className='cvat-qc-header-more-btn'>
                                    Thêm <DownOutlined style={{ fontSize: 10 }} />
                                </Button>
                            </Dropdown>
                        )}
                    </div>
                </div>

                {/* Pipeline stepper lives once, in the top toolbar status badge (not duplicated here). */}
                {showNavigationControls && (
                    <div className='cvat-qc-header-row2'>
                        <div className='cvat-qc-header-nav-group'>
                            <div className='cvat-qc-view-radios'>
                                <Radio.Group
                                    size='small'
                                    optionType='button'
                                    value={viewMode}
                                    onChange={(e) => onChangeViewMode(e.target.value as 'frame' | 'all')}
                                >
                                    <Radio.Button value='frame'>{`F:${visibleFrameCount}`}</Radio.Button>
                                    <Radio.Button value='all'>{`Tất cả:${visibleAllCount}`}</Radio.Button>
                                </Radio.Group>
                            </div>
                            <div className='cvat-qc-header-frame-nav'>
                                <Button
                                    size='small'
                                    type='text'
                                    icon={<LeftOutlined />}
                                    disabled={nearestLeft === undefined}
                                    onClick={() => nearestLeft !== undefined && onJumpFrame(nearestLeft)}
                                    title='Lỗi trước'
                                />
                                <Button
                                    size='small'
                                    type='text'
                                    icon={<RightOutlined />}
                                    disabled={nearestRight === undefined}
                                    onClick={() => nearestRight !== undefined && onJumpFrame(nearestRight)}
                                    title='Lỗi tiếp'
                                />
                            </div>
                        </div>
                    </div>
                )}
            </div>

            {rejectionNote && (
                <div className='cvat-qc-rejection-banner'>
                    <Text strong style={{ fontSize: 11.5 }}>
                        <WarningOutlined /> Yêu cầu sửa lại
                    </Text>
                    <span>
                        {typeof rejectionNote === 'string' ?
                            rejectionNote :
                            `${rejectionNote.note}${rejectionNote.author ? ` — ${rejectionNote.author}` : ''}`}
                    </span>
                </div>
            )}
        </>
    );
}
