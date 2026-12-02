import { Component, type ErrorInfo, type ReactNode } from 'react';

type Props = { children: ReactNode; label?: string; fullPage?: boolean };
type State = { failed: boolean };

/** Catches a render error so one broken section shows a message and a retry, never a blank screen. Technical detail goes to the console only. */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('ui_error', this.props.label ?? 'app', error.message, info.componentStack?.split('\n').slice(0, 4).join(' | '));
  }

  render() {
    if (!this.state.failed) return this.props.children;
    const what = this.props.label ? `The ${this.props.label} section` : 'This page';
    return (
      <div className={this.props.fullPage ? 'loading-screen' : undefined} role="alert">
        <p className="error-banner">{what} could not be shown. Your data is safe; nothing was changed. Try again, and if it keeps happening, reload the page.</p>
        <button type="button" className="secondary-button" onClick={() => this.setState({ failed: false })}>Try again</button>
        {this.props.fullPage && <button type="button" className="secondary-button" onClick={() => window.location.reload()}>Reload page</button>}
      </div>
    );
  }
}
