// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, { useEffect, useState } from 'react';
import { useHistory, useLocation } from 'react-router';
import { useSelector } from 'react-redux';
import Button from 'antd/lib/button';
import Tooltip from 'antd/lib/tooltip';
import { CombinedState } from 'reducers';
import { getCore } from 'cvat-core-wrapper';

interface Props {
    targetProps?: {
        history?: { push: (path: string) => void };
        location?: { pathname: string };
    };
}

let cachedSupervisorState: { userId: number; isSupervisor: boolean } | null = null;

export default function HeaderQcNavItem(props?: Props): JSX.Element | null {
    const hookHistory = useHistory();
    const hookLocation = useLocation();
    const history = props?.targetProps?.history || hookHistory;
    const location = props?.targetProps?.location || hookLocation;
    const user = useSelector((state: CombinedState) => state.auth.user);

    const isStaffOrSuper = Boolean(user?.isStaff || user?.isSuperuser);
    const [isSupervisor, setIsSupervisor] = useState<boolean>(() => {
        if (isStaffOrSuper) return true;
        if (user?.id && cachedSupervisorState && cachedSupervisorState.userId === user.id) {
            return cachedSupervisorState.isSupervisor;
        }
        return false;
    });

    useEffect(() => {
        if (isStaffOrSuper) {
            setIsSupervisor(true);
            return;
        }
        if (!user?.id) {
            setIsSupervisor(false);
            return;
        }
        if (cachedSupervisorState && cachedSupervisorState.userId === user.id) {
            setIsSupervisor(cachedSupervisorState.isSupervisor);
            return;
        }

        let isMounted = true;
        const checkSupervisorRole = async (): Promise<void> => {
            try {
                const core = getCore();
                const resp = await core.server.request(
                    `${core.config.backendAPI}/server/qc-dashboard-summary`,
                    { method: 'GET' },
                ) as { data: { user_role?: string | null } };
                const role = resp?.data?.user_role;
                const allowed = Boolean(role && ['l1_qc', 'l2_qc', 'dept_head'].includes(role));
                cachedSupervisorState = { userId: user.id, isSupervisor: allowed };
                if (isMounted) {
                    setIsSupervisor(allowed);
                }
            } catch {
                cachedSupervisorState = { userId: user.id, isSupervisor: false };
                if (isMounted) {
                    setIsSupervisor(false);
                }
            }
        };

        void checkSupervisorRole();
        return () => {
            isMounted = false;
        };
    }, [user?.id, isStaffOrSuper]);

    if (!isSupervisor) {
        return null;
    }

    const isActive = location?.pathname?.startsWith('/qc-dashboard');
    const baseClass = 'cvat-header-qc-button cvat-header-button';
    const className = isActive ? `${baseClass} cvat-active-header-button` : baseClass;

    return (
        <Tooltip title='Trung tâm Quản lý Chất lượng & Lỗi 3D'>
            <Button
                className={className}
                type='link'
                value='qc-dashboard'
                href='/qc-dashboard'
                onClick={(event: React.MouseEvent): void => {
                    event.preventDefault();
                    history.push('/qc-dashboard');
                }}
            >
                Quản lý QC
            </Button>
        </Tooltip>
    );
}
