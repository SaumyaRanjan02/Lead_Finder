from django import forms


class SearchForm(forms.Form):
    product = forms.CharField(
        label='Product or business type',
        max_length=200,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. dentist, CA firm, interior designer'}),
    )
    city = forms.CharField(
        label='City',
        max_length=200,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. Bhubaneswar'}),
    )

    def clean_product(self):
        return ' '.join(self.cleaned_data['product'].split())

    def clean_city(self):
        return ' '.join(self.cleaned_data['city'].split())
