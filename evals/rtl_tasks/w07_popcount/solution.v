module popcount (
    input  wire [7:0] data,
    output reg  [3:0] count
);
    integer i;

    always @* begin
        count = 4'd0;
        for (i = 0; i < 8; i = i + 1)
            count = count + {3'd0, data[i]};
    end
endmodule
