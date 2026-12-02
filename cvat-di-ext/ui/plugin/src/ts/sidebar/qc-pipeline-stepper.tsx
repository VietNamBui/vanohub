// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

import React from 'react';

import { getPipelineLabel, getWorkStateLabel } from './qc-types';

const PIPELINE_ORDER = ['annotator', 'l1_qc', 'l2_qc', 'dept_head'];

const SHORT_LABELS: Record<string, string> = {
    annotator: 'Anno',
    l1_qc: 'QC1',
    l2_qc: 'QC2',
    dept_head: 'PM',
};

interface Props {
    pipelineStep: string;
    workState?: string;
    // false when the job was not sampled for L2 QC and goes from L1 QC straight to Dept Head
    l2Required?: boolean;
    compact?: boolean;
}

// Shows where a job stands on the Annotator -> L1 QC -> L2 QC -> Dept Head pipeline.
export default function QcPipelineStepper(props: Props): JSX.Element {
    const {
        pipelineStep, workState, l2Required, compact,
    } = props;
    const normalizedStep = pipelineStep === 'team_lead' ? 'l1_qc' : pipelineStep;
    const currentIdx = normalizedStep === 'completed' ?
        PIPELINE_ORDER.length :
        PIPELINE_ORDER.indexOf(normalizedStep);
    const rejected = workState === 'rejected';
    // Pre-QC (and any step this component does not know) precedes the pipeline: show it as a leading chip
    // instead of rendering every step as "todo" with nothing highlighted.
    let offPipelineLabel = '';
    if (normalizedStep === 'pre_qc') offPipelineLabel = compact ? 'Tiền' : 'Tiền QC';
    else if (normalizedStep && currentIdx === -1) offPipelineLabel = getPipelineLabel(normalizedStep);
    const summary = `Quy trình: ${getPipelineLabel(pipelineStep)}${workState ? ` (${getWorkStateLabel(workState)})` : ''}`;

    return (
        <span className={`cvat-qc-stepper ${compact ? 'compact' : ''}`} title={summary}>
            {offPipelineLabel && (
                <>
                    <span className='cvat-qc-stepper-step current'>{offPipelineLabel}</span>
                    <span className='cvat-qc-stepper-sep'>›</span>
                </>
            )}
            {PIPELINE_ORDER.map((step, idx) => {
                let status = 'todo';
                if (idx < currentIdx) status = 'done';
                else if (idx === currentIdx) status = rejected ? 'current rejected' : 'current';
                if (step === 'l2_qc' && l2Required === false && idx !== currentIdx) status = 'skipped';
                return (
                    <React.Fragment key={step}>
                        {idx > 0 && <span className='cvat-qc-stepper-sep'>›</span>}
                        <span className={`cvat-qc-stepper-step ${status}`}>
                            {compact ? SHORT_LABELS[step] : getPipelineLabel(step)}
                        </span>
                    </React.Fragment>
                );
            })}
            {normalizedStep === 'completed' && (
                <>
                    <span className='cvat-qc-stepper-sep'>›</span>
                    <span className='cvat-qc-stepper-step done'>✓</span>
                </>
            )}
        </span>
    );
}
