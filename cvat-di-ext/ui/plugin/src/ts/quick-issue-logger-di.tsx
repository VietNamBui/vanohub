// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React, {
    createContext, useContext, useMemo, type ReactNode,
} from 'react';
import { getCore, type Issue, type Job } from 'cvat-core-wrapper';

import { fetchIssueTaxonomy } from './utils/issue-taxonomy';
import type { QuickIssueLoggerGateway } from './utils/quick-issue-logger-core';

export const defaultQuickIssueLoggerGateway: QuickIssueLoggerGateway = {
    fetchTaxonomy: (jobId, userKey) => fetchIssueTaxonomy(jobId, userKey),
    openIssue: async (job: Job, payload: { frame: number; position: number[]; message: string }): Promise<Issue> => {
        const core = getCore();
        // CRITICAL (cvat-core/src/issue.ts:75): pass position via constructor ONLY.
        const issue = new core.classes.Issue({
            job: job.id,
            frame: payload.frame,
            position: payload.position,
        });
        return job.openIssue(issue, payload.message);
    },
};

const QuickIssueLoggerGatewayContext = createContext<QuickIssueLoggerGateway>(
    defaultQuickIssueLoggerGateway,
);

/** React Context DI provider allowing host components and unit tests to inject/override gateway methods. */
export function QuickIssueLoggerProvider({
    gateway,
    children,
}: {
    gateway?: Partial<QuickIssueLoggerGateway>;
    children: ReactNode;
}): JSX.Element {
    const parentGateway = useContext(QuickIssueLoggerGatewayContext);
    const merged = useMemo<QuickIssueLoggerGateway>(
        () => (gateway ? { ...parentGateway, ...gateway } : parentGateway),
        [parentGateway, gateway],
    );
    return (
        <QuickIssueLoggerGatewayContext.Provider value={merged}>
            {children}
        </QuickIssueLoggerGatewayContext.Provider>
    );
}

/** Retrieve the injected QuickIssueLoggerGateway with optional local prop overrides. */
export function useQuickIssueLoggerGateway(
    override?: Partial<QuickIssueLoggerGateway>,
): QuickIssueLoggerGateway {
    const ctx = useContext(QuickIssueLoggerGatewayContext);
    return useMemo(
        () => (override ? { ...ctx, ...override } : ctx),
        [ctx, override],
    );
}
