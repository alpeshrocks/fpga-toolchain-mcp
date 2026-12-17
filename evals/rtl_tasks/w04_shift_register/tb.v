`timescale 1ns / 1ps
module hidden_tb;
    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg        load = 1'b0;
    reg        shift = 1'b0;
    reg  [7:0] din = 8'd0;
    reg        serial_in = 1'b0;
    wire [7:0] q;
    wire       serial_out;
    integer    errors = 0;
    integer    i;
    reg  [7:0] model;
    reg [15:0] stream = 16'b1011_0010_1110_0101;

    shift_register dut (
        .clk(clk), .rst(rst), .load(load), .shift(shift), .din(din),
        .serial_in(serial_in), .q(q), .serial_out(serial_out)
    );

    always #5 clk = ~clk;

    task check(input [255:0] what);
        begin
            if (q !== model) begin
                $display("FAIL: %0s: q=%b expected=%b at t=%0t", what, q, model, $time);
                errors = errors + 1;
            end
            if (serial_out !== model[7]) begin
                $display("FAIL: %0s: serial_out=%b expected=%b at t=%0t", what, serial_out, model[7], $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        repeat (2) @(posedge clk);
        #1 model = 8'd0;
        check("reset");
        rst = 1'b0;
        din = 8'hA5; load = 1'b1; shift = 1'b1;
        @(posedge clk);
        #1 model = 8'hA5;
        check("load wins over shift");
        load = 1'b0;
        for (i = 0; i < 16; i = i + 1) begin
            serial_in = stream[i];
            @(posedge clk);
            #1 model = {model[6:0], stream[i]};
            check("shift left");
        end
        shift = 1'b0;
        serial_in = ~serial_in;
        repeat (2) @(posedge clk);
        #1 check("hold");
        rst = 1'b1;
        @(posedge clk);
        #1 model = 8'd0;
        check("synchronous reset");
        if (errors == 0) $display("PASS: shift_register");
        $finish;
    end
endmodule
