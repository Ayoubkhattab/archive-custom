import { Component, Input, inject } from '@angular/core'
import { Title } from '@angular/platform-browser'
import { Router } from '@angular/router'
import { NgbPopoverModule } from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { TourNgBootstrapModule } from 'ngx-ui-tour-ng-bootstrap'
import { getPageMeta } from 'src/app/data/page-meta'
import { environment } from 'src/environments/environment'

@Component({
  selector: 'pngx-page-header',
  templateUrl: './page-header.component.html',
  styleUrls: ['./page-header.component.scss'],
  imports: [NgbPopoverModule, NgxBootstrapIconsModule, TourNgBootstrapModule],
})
export class PageHeaderComponent {
  private titleService = inject(Title)
  private router = inject(Router)

  readonly meta = getPageMeta(this.router.url ?? '')

  _title = ''

  @Input()
  set title(title: string) {
    this._title = title
    this.titleService.setTitle(`${this.title} - ${environment.appTitle}`)
  }

  get title() {
    return this._title
  }

  @Input()
  subTitle: string = ''

  @Input()
  info: string

  @Input()
  infoLink: string

  // Not a routerLink, which would require an ActivatedRoute in every host.
  goHome(event: Event) {
    event.preventDefault()
    this.router.navigate(['/dashboard'])
  }
}
