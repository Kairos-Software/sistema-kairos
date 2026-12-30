class SoloLecturaKairosRemote:
    """La base de KairosRemote es de otro sistema: nunca se migra ni se escribe en ella."""

    def db_for_write(self, model, **hints):
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db == 'kairosremote':
            return False
        return None
