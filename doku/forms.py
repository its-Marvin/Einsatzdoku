from django.core.exceptions import ValidationError
from django.forms import ModelForm
from django.forms.widgets import TextInput
from .models import Zug, Ort


class ZugForm(ModelForm):
    class Meta:
        model = Zug
        fields = '__all__'
        widgets = {
            'Farbe': TextInput(attrs={'type': 'color'}),
        }

    def clean_Name(self):
        name = self.cleaned_data['Name']
        if name.casefold() == "gesamt":
            raise ValidationError("\"Gesamt\" ist für die Summe reserviert. Bitte einen anderen Namen wählen.")
        return name


class OrtForm(ModelForm):
    class Meta:
        model = Ort
        fields = '__all__'
        widgets = {
            'Farbe': TextInput(attrs={'type': 'color'}),
        }
