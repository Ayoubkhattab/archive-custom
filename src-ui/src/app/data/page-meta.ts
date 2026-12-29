/** Title, icon and one-line description of each page, keyed by its first URL segment. */
export interface PageMeta {
  title: string
  icon: string
  description: string
  /** Short header without the icon, for pages where height matters. */
  compact?: boolean
}

export function getPageMeta(url: string): PageMeta {
  const [section, sub] = url
    .split(/[?#]/)[0]
    .split('/')
    .filter((part) => part.length)

  const pages: Record<string, PageMeta> = {
    dashboard: {
      title: $localize`:@@page.dashboard.title:Dashboard`,
      icon: 'house',
      description: $localize`:@@page.dashboard.description:An overview of the archive.`,
    },
    documents: {
      title: $localize`:@@page.documents.title:Documents`,
      icon: 'files',
      description: $localize`:@@page.documents.description:Browse, filter and manage the archived documents.`,
    },
    uploads: {
      title: $localize`:@@nav.uploads:Uploads`,
      icon: 'cloud-arrow-up',
      description: $localize`:@@page.uploads.description:Follow files being archived.`,
    },
    folders: {
      title: $localize`:@@nav.folders:Folders`,
      icon: 'folder',
      description: $localize`:@@page.folders.description:Browse documents by folder.`,
    },
    ai: {
      title: $localize`:@@page.ai.title:AI chat`,
      icon: 'chat-square-dots',
      description: $localize`:@@page.ai.description:Ask questions about your documents.`,
    },
    tags: {
      title: $localize`:@@page.tags.title:Tags`,
      icon: 'tags',
      description: $localize`:@@page.tags.description:Manage the tags used to classify documents.`,
    },
    documenttypes: {
      title: $localize`:@@page.documentTypes.title:Document types`,
      icon: 'hash',
      description: $localize`:@@page.documentTypes.description:Manage the kinds of documents in the archive.`,
    },
    correspondents: {
      title: $localize`:@@page.correspondents.title:Correspondents`,
      icon: 'person',
      description: $localize`:@@page.correspondents.description:Manage the parties documents come from or go to.`,
    },
    storagepaths: {
      title: $localize`:@@page.storagePaths.title:Storage paths`,
      icon: 'folder',
      description: $localize`:@@page.storagePaths.description:Manage where document files are stored.`,
    },
    customfields: {
      title: $localize`:@@page.customFields.title:Custom fields`,
      icon: 'ui-radios',
      description: $localize`:@@page.customFields.description:Define additional fields for documents.`,
    },
    savedviews: {
      title: $localize`:@@page.savedViews.title:Saved views`,
      icon: 'window-stack',
      description: $localize`:@@page.savedViews.description:Manage your saved searches and views.`,
    },
    workflows: {
      title: $localize`:@@page.workflows.title:Workflows`,
      icon: 'boxes',
      description: $localize`:@@page.workflows.description:Automate how documents are processed.`,
    },
    mail: {
      title: $localize`:@@page.mail.title:Mail`,
      icon: 'envelope',
      description: $localize`:@@page.mail.description:Manage mail accounts and rules.`,
    },
    trash: {
      title: $localize`:@@page.trash.title:Trash`,
      icon: 'trash',
      description: $localize`:@@page.trash.description:Restore or permanently delete documents.`,
    },
    settings: {
      title: $localize`:@@page.settings.title:Settings`,
      icon: 'gear',
      description: $localize`:@@page.settings.description:Adjust how the application looks and behaves.`,
    },
    config: {
      title: $localize`:@@page.config.title:Configuration`,
      icon: 'sliders2-vertical',
      description: $localize`:@@page.config.description:System-wide configuration.`,
    },
    usersgroups: {
      title: $localize`:@@page.users.title:Users & Groups`,
      icon: 'people',
      description: $localize`:@@page.users.description:Manage system users and their permissions.`,
    },
    tasks: {
      title: $localize`:@@page.tasks.title:File tasks`,
      icon: 'list-task',
      description: $localize`:@@page.tasks.description:Follow background file processing.`,
    },
    logs: {
      title: $localize`:@@page.logs.title:Logs`,
      icon: 'text-left',
      description: $localize`:@@page.logs.description:Read the application logs.`,
    },
  }

  if (section === 'documents' && sub) {
    return { ...pages.documents, description: '', compact: true }
  }
  if (section === 'view') {
    return pages.documents
  }
  // settings/mail, settings/usersgroups and the like are pages of their own.
  if (section === 'settings' && pages[sub]) {
    return pages[sub]
  }
  return pages[section] ?? pages.dashboard
}
