// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    useCallback, useEffect, useMemo, useState,
} from 'react';
import Alert from 'antd/lib/alert';
import Checkbox from 'antd/lib/checkbox';
import Modal from 'antd/lib/modal';
import Select from 'antd/lib/select';
import Text from 'antd/lib/typography/Text';
import { getCore } from 'cvat-core-wrapper';
import { JobRosterData } from './utils/issue-taxonomy';

export interface RosterDraft {
    annotator_id?: number | null;
    l1_qc_id?: number | null;
    l2_qc_id?: number | null;
    dept_head_id?: number | null;
    apply_to_task?: boolean;
}

type RosterSlotKey = 'annotator_id' | 'l1_qc_id' | 'l2_qc_id' | 'dept_head_id';

interface CandidateUser {
    id: number;
    username: string;
}

interface UserSelectOption {
    value: number;
    label: string;
    searchText: string;
}

interface QcRosterModalProps {
    open: boolean;
    saving: boolean;
    rosterData: JobRosterData | null;
    rosterDraft: RosterDraft;
    onChangeDraft: React.Dispatch<React.SetStateAction<RosterDraft>>;
    onSave: () => void;
    onCancel: () => void;
}

function isSeniorSlot(slotKey: RosterSlotKey): boolean {
    return slotKey === 'l2_qc_id' || slotKey === 'dept_head_id';
}

function parsePositiveUserId(raw: string): number | null {
    const match = /^#?(\d+)$/.exec(raw.trim());
    if (!match) return null;
    const parsed = Number(match[1]);
    return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

export default function QcRosterModal({
    open,
    saving,
    rosterData,
    rosterDraft,
    onChangeDraft,
    onSave,
    onCancel,
}: QcRosterModalProps): JSX.Element {
    const [fallbackUsers, setFallbackUsers] = useState<CandidateUser[]>([]);
    const [loadingUsers, setLoadingUsers] = useState<boolean>(false);
    const [searchBySlot, setSearchBySlot] = useState<Partial<Record<RosterSlotKey, string>>>({});

    const actorRole = rosterData?.user_role || '';
    const canManageSenior = Boolean(
        (rosterData as any)?.can_manage_senior_roster ??
        (actorRole === 'dept_head'),
    );

    const serverCandidates = useMemo<CandidateUser[]>(() => {
        const raw = (rosterData as any)?.candidate_users;
        if (!Array.isArray(raw)) return [];
        const out: CandidateUser[] = [];
        for (const item of raw) {
            const uid = Number(item?.id);
            const uname = String(item?.username || '').trim();
            if (Number.isInteger(uid) && uid > 0) {
                out.push({ id: uid, username: uname });
            }
        }
        return out;
    }, [rosterData]);

    useEffect(() => {
        if (!open) {
            setSearchBySlot({});
            return undefined;
        }
        if (serverCandidates.length > 0) {
            return undefined;
        }
        let cancelled = false;
        setLoadingUsers(true);
        Promise.resolve()
            .then(() => getCore().users.get({ limit: 100 }))
            .then((res: any) => {
                if (cancelled) return;
                const loaded: CandidateUser[] = [];
                if (Array.isArray(res)) {
                    for (const u of res) {
                        const uid = Number(u?.id);
                        const uname = String(u?.username || '').trim();
                        if (Number.isInteger(uid) && uid > 0) {
                            loaded.push({ id: uid, username: uname });
                        }
                    }
                }
                setFallbackUsers(loaded);
            })
            .catch(() => {
                if (!cancelled) {
                    setFallbackUsers([]);
                }
            })
            .finally(() => {
                if (!cancelled) {
                    setLoadingUsers(false);
                }
            });
        return () => {
            cancelled = true;
        };
    }, [open, serverCandidates.length]);

    // Ensure non-senior managers (e.g. l1_qc) never carry forbidden senior keys in rosterDraft
    useEffect(() => {
        if (!open || !rosterData || canManageSenior) return;
        if (
            Object.prototype.hasOwnProperty.call(rosterDraft, 'l2_qc_id') ||
            Object.prototype.hasOwnProperty.call(rosterDraft, 'dept_head_id')
        ) {
            onChangeDraft((prev) => {
                if (
                    !Object.prototype.hasOwnProperty.call(prev, 'l2_qc_id') &&
                    !Object.prototype.hasOwnProperty.call(prev, 'dept_head_id')
                ) {
                    return prev;
                }
                const next: RosterDraft = { ...prev };
                delete next.l2_qc_id;
                delete next.dept_head_id;
                return next;
            });
        }
    }, [open, rosterData, canManageSenior, rosterDraft, onChangeDraft]);

    const mergedUsers = useMemo<CandidateUser[]>(() => {
        const byId = new Map<number, string>();
        for (const u of serverCandidates) {
            if (u.id > 0) {
                byId.set(u.id, u.username || byId.get(u.id) || '');
            }
        }
        for (const u of fallbackUsers) {
            if (u.id > 0 && (!byId.has(u.id) || !byId.get(u.id))) {
                byId.set(u.id, u.username || byId.get(u.id) || '');
            }
        }
        if (rosterData?.usernames) {
            for (const [idKey, uname] of Object.entries(rosterData.usernames)) {
                const uid = Number(idKey);
                const cleanName = String(uname || '').trim();
                if (Number.isInteger(uid) && uid > 0 && (!byId.has(uid) || !byId.get(uid))) {
                    byId.set(uid, cleanName);
                }
            }
        }
        return Array.from(byId.entries())
            .map(([id, username]) => ({ id, username }))
            .sort((a, b) => {
                const aName = a.username.toLowerCase();
                const bName = b.username.toLowerCase();
                if (aName && bName && aName !== bName) return aName.localeCompare(bName);
                if (aName && !bName) return -1;
                if (!aName && bName) return 1;
                return a.id - b.id;
            });
    }, [serverCandidates, fallbackUsers, rosterData?.usernames]);

    const usernameById = useMemo<Map<number, string>>(() => {
        const map = new Map<number, string>();
        for (const u of mergedUsers) {
            if (u.username) {
                map.set(u.id, u.username);
            }
        }
        return map;
    }, [mergedUsers]);

    const baseOptions = useMemo<UserSelectOption[]>(
        () => mergedUsers.map((u) => {
            const label = u.username ? `@${u.username} (#${u.id})` : `Người dùng (#${u.id})`;
            const searchText = `${u.username} @${u.username} ${u.id} #${u.id}`.toLowerCase();
            return { value: u.id, label, searchText };
        }),
        [mergedUsers],
    );

    const updateSlot = useCallback((slotKey: RosterSlotKey, nextVal: number | null): void => {
        if (!canManageSenior && isSeniorSlot(slotKey)) {
            return;
        }
        onChangeDraft((prev) => {
            const next: RosterDraft = {
                ...prev,
                [slotKey]: nextVal,
            };
            if (!canManageSenior) {
                delete next.l2_qc_id;
                delete next.dept_head_id;
            }
            return next;
        });
    }, [canManageSenior, onChangeDraft]);

    const resolveEffectiveOrDraft = useCallback((slotKey: RosterSlotKey): number | null => {
        if (!canManageSenior && isSeniorSlot(slotKey)) {
            const lockedVal = rosterData?.effective_roster?.[slotKey] ?? rosterData?.roster?.[slotKey];
            return typeof lockedVal === 'number' && lockedVal > 0 ? lockedVal : null;
        }
        if (Object.prototype.hasOwnProperty.call(rosterDraft, slotKey) && rosterDraft[slotKey] !== undefined) {
            const draftVal = rosterDraft[slotKey];
            return typeof draftVal === 'number' && draftVal > 0 ? draftVal : null;
        }
        const effVal = rosterData?.effective_roster?.[slotKey];
        return typeof effVal === 'number' && effVal > 0 ? effVal : null;
    }, [canManageSenior, rosterDraft, rosterData]);

    const candidateAnnotatorId = resolveEffectiveOrDraft('annotator_id');
    const candidateL1QcId = resolveEffectiveOrDraft('l1_qc_id');
    const candidateL2QcId = resolveEffectiveOrDraft('l2_qc_id');
    const hasSelfReviewConflict = (
        candidateAnnotatorId !== null &&
        (candidateAnnotatorId === candidateL1QcId || candidateAnnotatorId === candidateL2QcId)
    );

    const slots: Array<{ key: RosterSlotKey; label: string; effective?: number | null }> = [
        { key: 'annotator_id', label: 'Annotator', effective: rosterData?.effective_roster?.annotator_id },
        { key: 'l1_qc_id', label: 'QC Lv1', effective: rosterData?.effective_roster?.l1_qc_id },
        { key: 'l2_qc_id', label: 'QC Lv2', effective: rosterData?.effective_roster?.l2_qc_id },
        { key: 'dept_head_id', label: 'PM', effective: rosterData?.effective_roster?.dept_head_id },
    ];

    return (
        <Modal
            open={open}
            title='Phân công QC'
            okText='Lưu'
            cancelText='Hủy'
            confirmLoading={saving}
            okButtonProps={{ disabled: hasSelfReviewConflict }}
            onOk={() => {
                if (!hasSelfReviewConflict) {
                    onSave();
                }
            }}
            onCancel={onCancel}
        >
            <p style={{ marginBottom: 12, fontSize: 12, color: '#8c8c8c' }}>
                Chọn tài khoản cho từng bước QC. Xóa trống để dùng mặc định.
            </p>

            {hasSelfReviewConflict && (
                <Alert
                    type='warning'
                    showIcon
                    message='Annotator không thể kiêm QC Lv1 / QC Lv2 / PM'
                    style={{ marginBottom: 12, fontSize: 12 }}
                />
            )}

            {slots.map(({ key, label, effective }) => {
                const locked = !canManageSenior && isSeniorSlot(key);
                const uname = effective ?
                    (usernameById.get(effective) || rosterData?.usernames?.[String(effective)]) :
                    undefined;

                const rawValue = locked ?
                    (rosterDraft[key] !== undefined ? rosterDraft[key] : (rosterData?.roster?.[key] ?? effective ?? null)) :
                    (rosterDraft[key] ?? null);
                const selectedValue = typeof rawValue === 'number' && rawValue > 0 ? rawValue : undefined;

                const searchQuery = searchBySlot[key] || '';
                const typedNumericId = parsePositiveUserId(searchQuery);

                const slotOptions: UserSelectOption[] = [...baseOptions];
                if (
                    selectedValue !== undefined &&
                    !slotOptions.some((opt) => opt.value === selectedValue)
                ) {
                    const knownName = usernameById.get(selectedValue);
                    slotOptions.unshift({
                        value: selectedValue,
                        label: knownName ? `@${knownName} (#${selectedValue})` : `Người dùng (#${selectedValue})`,
                        searchText: `${knownName || ''} ${selectedValue} #${selectedValue}`.toLowerCase(),
                    });
                }
                if (
                    typedNumericId !== null &&
                    !slotOptions.some((opt) => opt.value === typedNumericId)
                ) {
                    slotOptions.push({
                        value: typedNumericId,
                        label: `Người dùng (#${typedNumericId})`,
                        searchText: `${typedNumericId} #${typedNumericId} user`.toLowerCase(),
                    });
                }

                return (
                    <div key={key} style={{ marginBottom: 12 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4, fontSize: 12 }}>
                            <span>
                                <Text strong>{label}</Text>
                                {locked && (
                                    <Text type='secondary' style={{ marginLeft: 6, fontSize: 11 }}>
                                        (Chỉ PM được sửa)
                                    </Text>
                                )}
                            </span>
                            {effective !== undefined && (
                                <Text type='secondary' style={{ fontSize: 11 }}>
                                    {effective ?
                                        `Đang áp dụng: #${effective}${uname ? ` (@${uname})` : ''}` :
                                        'Chưa phân công'}
                                </Text>
                            )}
                        </div>
                        <Select<number, UserSelectOption>
                            style={{ width: '100%' }}
                            showSearch
                            allowClear
                            disabled={locked}
                            loading={loadingUsers}
                            placeholder='Tìm @username hoặc ID'
                            value={selectedValue}
                            options={slotOptions}
                            optionFilterProp='label'
                            filterOption={(input, option) => {
                                const q = input.trim().toLowerCase();
                                if (!q) return true;
                                const hay = String(option?.searchText || option?.label || '').toLowerCase();
                                return hay.includes(q);
                            }}
                            onSearch={(txt) => {
                                setSearchBySlot((prev) => ({ ...prev, [key]: txt }));
                            }}
                            onDropdownVisibleChange={(vis) => {
                                if (!vis && searchBySlot[key]) {
                                    setSearchBySlot((prev) => ({ ...prev, [key]: '' }));
                                }
                            }}
                            onChange={(val) => {
                                updateSlot(key, typeof val === 'number' && val > 0 ? val : null);
                                setSearchBySlot((prev) => ({ ...prev, [key]: '' }));
                            }}
                            notFoundContent={
                                loadingUsers ?
                                    'Đang tải...' :
                                    'Không tìm thấy — nhập ID số (VD: 12)'
                            }
                        />
                    </div>
                );
            })}

            <div style={{ marginTop: 14, paddingTop: 10, borderTop: '1px solid #f0f0f0' }}>
                <Checkbox
                    checked={Boolean(rosterDraft.apply_to_task)}
                    onChange={(e) => {
                        const checked = Boolean(e.target.checked);
                        onChangeDraft((prev) => {
                            const next: RosterDraft = {
                                ...prev,
                                apply_to_task: checked,
                            };
                            if (!canManageSenior) {
                                delete next.l2_qc_id;
                                delete next.dept_head_id;
                            }
                            return next;
                        });
                    }}
                >
                    <span style={{ fontSize: 12 }}>Áp dụng cho cả Task</span>
                </Checkbox>
            </div>
        </Modal>
    );
}
