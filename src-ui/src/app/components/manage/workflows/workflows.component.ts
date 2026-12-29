import { Component, OnInit, inject } from '@angular/core'
import { FormsModule, ReactiveFormsModule } from '@angular/forms'
import { NgbDropdownModule, NgbModal } from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { delay, takeUntil, tap } from 'rxjs'
import { Workflow } from 'src/app/data/workflow'
import {
  WorkflowAction,
  WorkflowActionType,
} from 'src/app/data/workflow-action'
import {
  DocumentSource,
  ScheduleDateField,
  WorkflowTrigger,
  WorkflowTriggerType,
} from 'src/app/data/workflow-trigger'
import { MATCH_ANY, MATCH_NONE } from 'src/app/data/matching-model'
import { AsyncPipe } from '@angular/common'
import { CorrespondentNamePipe } from 'src/app/pipes/correspondent-name.pipe'
import { DocumentTypeNamePipe } from 'src/app/pipes/document-type-name.pipe'
import { StoragePathNamePipe } from 'src/app/pipes/storage-path-name.pipe'
import { TagComponent } from '../../common/tag/tag.component'
import { IfPermissionsDirective } from 'src/app/directives/if-permissions.directive'
import { PermissionsService } from 'src/app/services/permissions.service'
import { WorkflowService } from 'src/app/services/rest/workflow.service'
import { ToastService } from 'src/app/services/toast.service'
import { ConfirmDialogComponent } from '../../common/confirm-dialog/confirm-dialog.component'
import { EditDialogMode } from '../../common/edit-dialog/edit-dialog.component'
import {
  WORKFLOW_ACTION_OPTIONS,
  WORKFLOW_TYPE_OPTIONS,
  WorkflowEditDialogComponent,
} from '../../common/edit-dialog/workflow-edit-dialog/workflow-edit-dialog.component'
import { PageHeaderComponent } from '../../common/page-header/page-header.component'
import { LoadingComponentWithPermissions } from '../../loading-component/loading.component'

/** Ready starting points: the dialog opens filled in, and nothing is saved
 *  until the user says so. */
export interface WorkflowPreset {
  id: string
  icon: string
  name: string
  hint: string
  trigger: Partial<WorkflowTrigger>
}

export const WORKFLOW_PRESETS: WorkflowPreset[] = [
  {
    id: 'incoming',
    icon: 'cloud-arrow-up',
    name: $localize`:@@wf.preset.incoming:Label every upload`,
    hint: $localize`:@@wf.preset.incomingHint:Give new files tags, a type or a folder as they arrive.`,
    trigger: {
      type: WorkflowTriggerType.Consumption,
      sources: [
        DocumentSource.ConsumeFolder,
        DocumentSource.ApiUpload,
        DocumentSource.WebUI,
      ],
      filter_filename: '*',
    },
  },
  {
    id: 'content',
    icon: 'search',
    name: $localize`:@@wf.preset.content:Classify by words in the text`,
    hint: $localize`:@@wf.preset.contentHint:When a document mentions certain words, classify it.`,
    trigger: {
      type: WorkflowTriggerType.DocumentAdded,
      matching_algorithm: MATCH_ANY,
    },
  },
  {
    id: 'yearly',
    icon: 'clock-history',
    name: $localize`:@@wf.preset.yearly:Review after a year`,
    hint: $localize`:@@wf.preset.yearlyHint:Mark documents a year after they were added.`,
    trigger: {
      type: WorkflowTriggerType.Scheduled,
      schedule_offset_days: 365,
      schedule_date_field: ScheduleDateField.Added,
    },
  },
]

@Component({
  selector: 'pngx-workflows',
  templateUrl: './workflows.component.html',
  styleUrls: ['./workflows.component.scss'],
  imports: [
    PageHeaderComponent,
    IfPermissionsDirective,
    FormsModule,
    ReactiveFormsModule,
    NgbDropdownModule,
    NgxBootstrapIconsModule,
    AsyncPipe,
    CorrespondentNamePipe,
    DocumentTypeNamePipe,
    StoragePathNamePipe,
    TagComponent,
  ],
})
export class WorkflowsComponent
  extends LoadingComponentWithPermissions
  implements OnInit
{
  private workflowService = inject(WorkflowService)
  permissionsService = inject(PermissionsService)
  private modalService = inject(NgbModal)
  private toastService = inject(ToastService)

  public workflows: Workflow[] = []

  readonly presets = WORKFLOW_PRESETS
  readonly ActionType = WorkflowActionType
  search = ''
  readonly searchLabel = $localize`:@@wf.search:Search workflows`
  status: 'all' | 'on' | 'off' = 'all'

  get enabledCount(): number {
    return this.workflows.filter((w) => w.enabled).length
  }

  get visible(): Workflow[] {
    const words = this.search.trim().toLowerCase()
    return this.workflows.filter(
      (w) =>
        (this.status === 'all' || w.enabled === (this.status === 'on')) &&
        (!words || w.name.toLowerCase().includes(words))
    )
  }

  triggerName(trigger: WorkflowTrigger): string {
    return WORKFLOW_TYPE_OPTIONS.find((o) => o.id === trigger.type)?.name ?? ''
  }

  actionName(action: WorkflowAction): string {
    return WORKFLOW_ACTION_OPTIONS.find((o) => o.id === action.type)?.name ?? ''
  }

  triggerIcon(trigger: WorkflowTrigger): string {
    return {
      [WorkflowTriggerType.Consumption]: 'cloud-arrow-up',
      [WorkflowTriggerType.DocumentAdded]: 'file-earmark-plus',
      [WorkflowTriggerType.DocumentUpdated]: 'pencil',
      [WorkflowTriggerType.Scheduled]: 'clock-history',
    }[trigger.type]
  }

  /** The conditions of a trigger in words, without ids. */
  conditions(trigger: WorkflowTrigger): string[] {
    const result: string[] = []
    if (trigger.type === WorkflowTriggerType.Scheduled) {
      const days = trigger.schedule_offset_days ?? 0
      result.push($localize`:@@wf.days:${days}:days: day offset`)
    }
    if (trigger.filter_filename && trigger.filter_filename !== '*') {
      const name = trigger.filter_filename
      result.push($localize`:@@wf.filename:File name: ${name}:name:`)
    }
    if (trigger.filter_path) {
      const path = trigger.filter_path
      result.push($localize`:@@wf.path:Path: ${path}:path:`)
    }
    if (trigger.match && trigger.matching_algorithm !== MATCH_NONE) {
      const words = trigger.match
      result.push($localize`:@@wf.words:Words: ${words}:words:`)
    }
    return result
  }

  usePreset(preset: WorkflowPreset): void {
    const trigger: WorkflowTrigger = {
      type: WorkflowTriggerType.Consumption,
      sources: [],
      filter_filename: null,
      filter_path: null,
      filter_mailrule: null,
      filter_has_tags: [],
      filter_has_all_tags: [],
      filter_has_not_tags: [],
      filter_has_not_correspondents: [],
      filter_has_not_document_types: [],
      filter_has_not_storage_paths: [],
      filter_custom_field_query: null,
      filter_has_correspondent: null,
      filter_has_document_type: null,
      filter_has_storage_path: null,
      matching_algorithm: MATCH_NONE,
      match: '',
      is_insensitive: true,
      schedule_offset_days: 0,
      schedule_is_recurring: false,
      schedule_recurring_interval_days: 1,
      schedule_date_field: ScheduleDateField.Added,
      schedule_date_custom_field: null,
      ...preset.trigger,
    }
    const action: WorkflowAction = {
      type: WorkflowActionType.Assignment,
      assign_title: null,
      assign_tags: [],
      assign_document_type: null,
      assign_correspondent: null,
      assign_storage_path: null,
      assign_owner: null,
      assign_view_users: [],
      assign_view_groups: [],
      assign_change_users: [],
      assign_change_groups: [],
      assign_custom_fields: [],
      assign_custom_fields_values: {},
    }
    this.editWorkflow(
      {
        id: null,
        name: preset.name,
        order: this.workflows.length + 1,
        enabled: true,
        triggers: [trigger],
        actions: [action],
      },
      true
    )
  }

  ngOnInit() {
    this.reload()
  }

  reload() {
    this.loading = true
    this.workflowService
      .listAll()
      .pipe(
        takeUntil(this.unsubscribeNotifier),
        tap((r) => (this.workflows = r.results)),
        delay(100)
      )
      .subscribe(() => {
        this.show = true
        this.loading = false
      })
  }

  getTypesList(template: Workflow): string {
    return template.triggers
      .map(
        (trigger) =>
          WORKFLOW_TYPE_OPTIONS.find((t) => t.id === trigger.type).name
      )
      .join(', ')
  }

  editWorkflow(workflow: Workflow, forceCreate: boolean = false) {
    const modal = this.modalService.open(WorkflowEditDialogComponent, {
      backdrop: 'static',
      size: 'xl',
    })
    modal.componentInstance.dialogMode =
      workflow && !forceCreate ? EditDialogMode.EDIT : EditDialogMode.CREATE
    if (workflow) {
      // quick "deep" clone so original doesn't get modified
      const clone = Object.assign({}, workflow)
      clone.actions = [...workflow.actions]
      clone.triggers = [...workflow.triggers]
      modal.componentInstance.object = clone
    }
    modal.componentInstance.succeeded
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe((newWorkflow) => {
        this.toastService.showInfo(
          $localize`Saved workflow "${newWorkflow.name}".`
        )
        this.workflowService.clearCache()
        this.reload()
      })
    modal.componentInstance.failed
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe((e) => {
        this.toastService.showError($localize`Error saving workflow.`, e)
      })
  }

  copyWorkflow(workflow: Workflow) {
    const clone = Object.assign({}, workflow)
    clone.id = null
    clone.name = `${workflow.name} (copy)`
    clone.actions = [
      ...workflow.actions.map((a) => {
        a.id = null
        if (a.webhook) {
          a.webhook.id = null
        }
        if (a.email) {
          a.email.id = null
        }
        return a
      }),
    ]
    clone.triggers = [
      ...workflow.triggers.map((t) => {
        t.id = null
        return t
      }),
    ]
    this.editWorkflow(clone, true)
  }

  deleteWorkflow(workflow: Workflow) {
    const modal = this.modalService.open(ConfirmDialogComponent, {
      backdrop: 'static',
    })
    modal.componentInstance.title = $localize`Confirm delete workflow`
    modal.componentInstance.messageBold = $localize`This operation will permanently delete this workflow.`
    modal.componentInstance.message = $localize`This operation cannot be undone.`
    modal.componentInstance.btnClass = 'btn-danger'
    modal.componentInstance.btnCaption = $localize`Proceed`
    modal.componentInstance.confirmClicked.subscribe(() => {
      modal.componentInstance.buttonsEnabled = false
      this.workflowService.delete(workflow).subscribe({
        next: () => {
          modal.close()
          this.toastService.showInfo(
            $localize`Deleted workflow "${workflow.name}".`
          )
          this.workflowService.clearCache()
          this.reload()
        },
        error: (e) => {
          this.toastService.showError(
            $localize`Error deleting workflow "${workflow.name}".`,
            e
          )
        },
      })
    })
  }

  toggleWorkflowEnabled(workflow: Workflow) {
    this.workflowService.patch(workflow).subscribe({
      next: () => {
        this.toastService.showInfo(
          workflow.enabled
            ? $localize`Enabled workflow "${workflow.name}"`
            : $localize`Disabled workflow "${workflow.name}"`
        )
        this.workflowService.clearCache()
        this.reload()
      },
      error: (e) => {
        this.toastService.showError(
          $localize`Error toggling workflow "${workflow.name}".`,
          e
        )
      },
    })
  }
}
