"""Validación del alta del primer administrador independiente del formulario web."""

import unittest

from pydantic import ValidationError

from api.ui.auth import SetupForm


class SetupFormTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Una petición directa al asistente no puede crear un acceso con usuario vacío
    # o solo espacios, ni con contraseña de menos de 6 caracteres; un alta válida
    # conserva los valores tal cual. Sin base de datos ni red.
    # ------------------------------------------------------------
    def test_rejects_empty_access(self):
        for user, password in (('', ''), ('   ', 'claveclave'), ('admin', ''), ('admin', '12345')):
            with self.assertRaises(ValidationError):
                SetupForm(admin_user=user, admin_password=password)
        form = SetupForm(admin_user='admin', admin_password='123456')
        self.assertEqual((form.admin_user, form.admin_password), ('admin', '123456'))


if __name__ == '__main__':
    unittest.main()
