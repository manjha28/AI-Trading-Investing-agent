import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { ErrorBoundary } from './ErrorBoundary';

afterEach(cleanup);

function Bomb({ explode }: { explode: boolean }) {
  if (explode) throw new Error('bad response shape');
  return <p>fine</p>;
}

describe('ErrorBoundary', () => {
  it('shows a plain message instead of a blank screen, keeps the rest of the page, and recovers on retry', () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    function Harness() {
      const [explode, setExplode] = useState(true);
      return (
        <div>
          <nav>sidebar stays</nav>
          <ErrorBoundary label="Signals"><Bomb explode={explode} /></ErrorBoundary>
          <button type="button" onClick={() => setExplode(false)}>fix the data</button>
        </div>
      );
    }
    render(<Harness />);
    expect(screen.getByText('sidebar stays')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toMatch(/The Signals section could not be shown/);
    expect(screen.queryByText(/bad response shape/)).toBeNull();                       // no technical detail on screen
    fireEvent.click(screen.getByRole('button', { name: 'fix the data' }));
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(screen.getByText('fine')).toBeTruthy();
    expect(log).toHaveBeenCalled();                                                    // the detail is in the console for diagnosis
    log.mockRestore();
  });
});
