from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import views
from .anmeldung import Anmeldung

app_name = 'doku'
urlpatterns = [
    path('', views.index, name='index'),
    path('Einsatz/all', views.get_aktive_einsaetze, name='alleEinsaetze'),
    path('Einsatz/liste', views.einsatz_liste, name='einsatzListe'),
    path('Einsatz/archiv/<int:jahr>', views.einsatz_archiv, name='einsatzArchiv'),
    path('Einsatz/add', views.neuer_Einsatz, name='neuerEinsatz'),
    path('Ort/<int:ort_id>', views.get_ort, name='getOrt'),
    path('Zug/<int:zug_id>', views.get_zug, name='getZug'),
    path('Stichwort/<str:stichwort_id>', views.get_stichwort, name='getStichwort'),
    path('Nachtmodus', views.toggleNightmode, name='toggleNightmode'),
    path('<int:einsatz_id>', views.einsatz, name='einsatz'),
    path('<int:einsatz_id>/state', views.einsatz_state, name='einsatzState'),
    path('<int:einsatz_id>/events', views.einsatz_events, name='einsatzEvents'),
    path('<int:einsatz_id>/export-pdf', views.einsatz_pdf_export, name='einsatzPDFExport'),
    path('<int:einsatz_id>/Einsatznummer', views.einsatznummer, name='einsatznummer'),
    path('<int:einsatz_id>/Einsatzleiter', views.einsatzleiter, name='einsatzleiter'),
    path('<int:einsatz_id>/Adresse', views.adresse, name='adresse'),
    path('<int:einsatz_id>/Meldung', views.meldung, name='Meldung'),
    path('<int:einsatz_id>/Meldung/neu', views.neue_Meldung, name='neueMeldung'),
    path('<int:einsatz_id>/Personal', views.summe_Personal, name='summePersonal'),
    path('<int:einsatz_id>/Fahrzeug/neu', views.neues_Fahrzeug, name='neuesFahrzeug'),
    path('<int:einsatz_id>/Zug', views.add_extra_zug, name='neuerZug'),
    path('<int:einsatz_id>/Person/neu', views.neue_Person, name='neuePerson'),
    path('<int:einsatz_id>/Aufgabe/neu', views.neue_Aufgabe, name='neueAufgabe'),
    path('<int:einsatz_id>/Aufgabe/<int:aufgabe_id>', views.aufgabe_aendern, name='aufgabe'),
    path('<int:einsatz_id>/Einsatzende', views.einsatzende, name='einsatzende'),
    path('<int:einsatz_id>/OEL', views.oel, name='oel'),
    path('<int:einsatz_id>/OEL/<int:einsatzstelle_id>/notiz', views.oel_einsatzstelle_notiz, name='neueNotiz'),
    path('training/', views.index_training, name='index_training'),
    path('training/all', views.get_aktive_trainings_einsaetze, name='alleTrainingsEinsaetze'),
    path('training/Einsatz', views.neues_Training, name='neuesTraining'),
    path('neuer_benutzer', views.neuer_benutzer, name='neuerBenutzer'),
    # Kein Passwort-Reset: dafuer waere ein Mailserver noetig, Passwoerter setzt der Admin zurueck
    path('Benutzer/login/', Anmeldung.as_view(), name='login'),
    path('Benutzer/logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('Benutzer/password_change/', auth_views.PasswordChangeView.as_view(
        success_url=reverse_lazy('doku:password_change_done')), name='password_change'),
    path('Benutzer/password_change/done/', auth_views.PasswordChangeDoneView.as_view(), name='password_change_done'),
    path('Logo/<str:kennung>', views.logo, name='logo'),
    path('healthz', views.healthz, name='healthz'),
]
