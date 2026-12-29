import { DatePipe } from '@angular/common'
import {
  Component,
  inject,
  NgZone,
  OnDestroy,
  OnInit,
  signal,
} from '@angular/core'

/** Time and date shown in the top bar. */
@Component({
  selector: 'pngx-topbar-clock',
  template: `
    <strong>{{ now() | date: 'shortTime' }}</strong>
    <span>{{ now() | date: 'fullDate' }}</span>
  `,
  styles: `
    :host {
      flex-direction: column;
      line-height: 1.35;
      white-space: nowrap;
    }
    span {
      font-size: 0.72rem;
      color: var(--bs-secondary-color);
    }
  `,
  imports: [DatePipe],
})
export class TopbarClockComponent implements OnInit, OnDestroy {
  private zone = inject(NgZone)
  readonly now = signal(new Date())
  private timer: ReturnType<typeof setInterval>

  ngOnInit(): void {
    // Outside the zone, so a ticking clock never keeps the app "unstable".
    this.zone.runOutsideAngular(() => {
      this.timer = setInterval(() => this.now.set(new Date()), 15000)
    })
  }

  ngOnDestroy(): void {
    clearInterval(this.timer)
  }
}
