import { useEffect, useState } from 'react';
import { subscribeSlowRequests } from '../api';

/** Shown while any request has been pending for more than 8 seconds: a quiet loading indicator, so the page never looks frozen. */
export function SlowBackendBanner() {
  const [slow, setSlow] = useState(0);
  useEffect(() => subscribeSlowRequests(setSlow), []);
  if (slow === 0) return null;
  return <div className="ui-row ui-muted" role="status" aria-live="polite" aria-busy="true"><span className="ui-spinner" aria-hidden="true" /> Loading…</div>;
}
