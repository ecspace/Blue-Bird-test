FROM odoo:19.0

# Python dependencies of the custom addons
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir -r /tmp/requirements.txt
